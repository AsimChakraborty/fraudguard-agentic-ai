import pytest

from app.messaging.messages import (
    JOB_TYPE_INVESTIGATE_CASE,
    JOB_TYPE_SCORE_TRANSACTION,
    InvalidMessageError,
    build_investigation_job,
    build_scoring_job,
    parse_job_message,
)
from app.messaging.publisher import PublisherError, RabbitPublisher
from app.messaging.queues import (
    ATTEMPT_HEADER,
    DLX_EXCHANGE,
    JOB_INVESTIGATION,
    JOB_SCORING,
    MAIN_EXCHANGE,
    RETRY_EXCHANGE,
    QueueTopology,
    RetryPolicy,
    declare_topology,
    dlq,
    retry_queue,
    retry_routing_key,
    work_queue,
)


def test_retry_policy_uses_exponential_backoff():
    policy = RetryPolicy(max_attempts=4, base_delay_ms=100)
    assert [policy.delay_ms(a) for a in (1, 2, 3)] == [100, 200, 400]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"max_attempts": 0}, "max_attempts"),
        ({"base_delay_ms": -1}, "base_delay_ms"),
    ],
)
def test_retry_policy_rejects_invalid_values(kwargs: dict, message: str):
    with pytest.raises(ValueError, match=message):
        RetryPolicy(**kwargs)


def test_queue_names():
    assert work_queue(JOB_SCORING) == "fraudguard.scoring"
    assert work_queue(JOB_INVESTIGATION) == "fraudguard.investigation"
    assert dlq(JOB_SCORING) == "fraudguard.scoring.dlq"
    assert retry_queue(JOB_SCORING, 2) == "fraudguard.scoring.retry.2"
    assert retry_routing_key(JOB_INVESTIGATION, 1) == "investigation.retry.1"


class RecordingChannel:
    def __init__(self) -> None:
        self.exchanges: list[dict] = []
        self.queues: list[dict] = []
        self.bindings: list[dict] = []

    def exchange_declare(self, **kwargs) -> None:
        self.exchanges.append(kwargs)

    def queue_declare(self, **kwargs) -> None:
        self.queues.append(kwargs)

    def queue_bind(self, **kwargs) -> None:
        self.bindings.append(kwargs)


def test_declare_topology_creates_durable_queues_dlq_and_retry_queues():
    channel = RecordingChannel()
    declare_topology(channel, QueueTopology(policy=RetryPolicy(max_attempts=3, base_delay_ms=500)))

    assert {e["exchange"] for e in channel.exchanges} == {
        MAIN_EXCHANGE,
        DLX_EXCHANGE,
        RETRY_EXCHANGE,
    }
    assert all(e["durable"] for e in channel.exchanges)

    queues = {q["queue"]: q for q in channel.queues}
    scoring = queues[work_queue(JOB_SCORING)]
    assert scoring["durable"] is True
    assert scoring["arguments"]["x-dead-letter-exchange"] == DLX_EXCHANGE
    assert scoring["arguments"]["x-dead-letter-routing-key"] == "scoring"
    assert work_queue(JOB_INVESTIGATION) in queues
    assert dlq(JOB_SCORING) in queues
    assert dlq(JOB_INVESTIGATION) in queues

    # max_attempts=3 -> retry queues for attempt 1 and 2 with exponential TTL
    assert retry_queue(JOB_SCORING, 1) in queues
    assert retry_queue(JOB_SCORING, 2) in queues
    assert retry_queue(JOB_SCORING, 3) not in queues
    assert queues[retry_queue(JOB_SCORING, 1)]["arguments"]["x-message-ttl"] == 500
    assert queues[retry_queue(JOB_SCORING, 2)]["arguments"]["x-message-ttl"] == 1000
    assert (
        queues[retry_queue(JOB_SCORING, 1)]["arguments"]["x-dead-letter-exchange"]
        == MAIN_EXCHANGE
    )

    bind_keys = {(b["queue"], b["exchange"], b["routing_key"]) for b in channel.bindings}
    assert (work_queue(JOB_SCORING), MAIN_EXCHANGE, "scoring") in bind_keys
    assert (dlq(JOB_SCORING), DLX_EXCHANGE, "scoring") in bind_keys
    assert (
        retry_queue(JOB_SCORING, 1),
        RETRY_EXCHANGE,
        "scoring.retry.1",
    ) in bind_keys


def test_scoring_job_roundtrip_with_amqp_properties():
    job = build_scoring_job("txn_demo_1001", correlation_id="corr-1")
    body, properties = job.to_amqp()
    assert properties.delivery_mode == 2
    assert properties.content_type == "application/json"
    assert properties.correlation_id == "corr-1"
    assert properties.headers == {ATTEMPT_HEADER: 1}

    parsed = parse_job_message(
        body,
        headers=properties.headers,
        correlation_id=properties.correlation_id,
        message_id=properties.message_id,
    )
    assert parsed.job_type == JOB_TYPE_SCORE_TRANSACTION
    assert parsed.payload == {"transaction_id": "txn_demo_1001"}
    assert parsed.correlation_id == "corr-1"
    assert parsed.message_id == properties.message_id
    assert parsed.attempt == 1
    assert parsed.routing_key == "scoring"


def test_investigation_job_build_and_parse():
    job = build_investigation_job("case_abc", correlation_id="corr-2")
    parsed = parse_job_message(
        job.to_body(), headers={"x-attempt": 2}, correlation_id=job.correlation_id
    )
    assert parsed.job_type == JOB_TYPE_INVESTIGATE_CASE
    assert parsed.payload == {"case_id": "case_abc"}
    assert parsed.attempt == 2
    assert parsed.routing_key == "investigation"


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"not-json", None),
        (b"[]", None),
        (b'{"job_type":"unknown","payload":{}}', None),
        (b'{"job_type":"score_transaction","payload":{}}', None),
        (b'{"job_type":"score_transaction","payload":{"transaction_id":""}}', None),
        (b'{"job_type":"investigate_case","payload":{"transaction_id":"x"}}', None),
        (
            b'{"job_type":"score_transaction","payload":{"transaction_id":"x"}}',
            {ATTEMPT_HEADER: "abc"},
        ),
        (
            b'{"job_type":"score_transaction","payload":{"transaction_id":"x"}}',
            {ATTEMPT_HEADER: 0},
        ),
    ],
)
def test_parse_rejects_malformed_messages(body: bytes, headers: dict | None):
    with pytest.raises(InvalidMessageError):
        parse_job_message(body, headers=headers)


def test_build_job_requires_identifier():
    with pytest.raises(ValueError):
        build_scoring_job("")
    with pytest.raises(ValueError):
        build_investigation_job("")


class FakePikaChannel:
    def __init__(self, *, fail_publish: bool = False) -> None:
        self.confirms_enabled = False
        self.is_open = True
        self.published: list[dict] = []
        self.fail_publish = fail_publish

    def confirm_delivery(self) -> None:
        self.confirms_enabled = True

    def exchange_declare(self, **kwargs) -> None:
        pass

    def queue_declare(self, **kwargs) -> None:
        pass

    def queue_bind(self, **kwargs) -> None:
        pass

    def basic_publish(self, **kwargs) -> None:
        if self.fail_publish:
            raise OSError("connection dropped")
        self.published.append(kwargs)

    def close(self) -> None:
        self.is_open = False


class FakePikaConnection:
    def __init__(self, channel: FakePikaChannel) -> None:
        self._channel = channel
        self.is_open = True

    def channel(self) -> FakePikaChannel:
        return self._channel

    def close(self) -> None:
        self.is_open = False


def test_rabbit_publisher_enables_confirms_and_publishes_persistently():
    fake_channel = FakePikaChannel()
    connection = FakePikaConnection(fake_channel)
    publisher = RabbitPublisher(connection_factory=lambda params: connection)

    publisher.publish_scoring_job("txn_demo_1001", correlation_id="corr-9")

    assert fake_channel.confirms_enabled is True
    assert len(fake_channel.published) == 1
    sent = fake_channel.published[0]
    assert sent["exchange"] == MAIN_EXCHANGE
    assert sent["routing_key"] == "scoring"
    assert sent["mandatory"] is True
    assert sent["properties"].delivery_mode == 2
    assert sent["properties"].correlation_id == "corr-9"
    publisher.close()
    assert fake_channel.is_open is False


def test_rabbit_publisher_closes_and_raises_on_publish_failure():
    fake_channel = FakePikaChannel(fail_publish=True)
    connection = FakePikaConnection(fake_channel)
    publisher = RabbitPublisher(connection_factory=lambda params: connection)

    with pytest.raises(PublisherError, match="failed to publish score_transaction"):
        publisher.publish_scoring_job("txn_demo_1001")
    assert connection.is_open is False
