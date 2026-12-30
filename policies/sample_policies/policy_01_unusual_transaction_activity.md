# FraudGuard Synthetic Policy 01 — Unusual Transaction Activity

This document is a synthetic internal procedure for portfolio demonstration only.
It is not legal, regulatory, or real institutional guidance.

## Unusual transaction activity

Investigate a transaction when its amount is far above the customer's historical
range, when it uses a new device, or when it is sent to a new merchant in a new
country. Compare the target transaction against at least three prior transactions
in the same customer history window before drawing conclusions.

A single anomaly is rarely sufficient on its own. Record each observed deviation
as a fact with the transaction identifiers that support it, and keep hypotheses
clearly separated from observed facts.

## Amount and velocity anomalies

A transaction whose amount exceeds several times the customer's average baseline
amount, especially when the baseline sample is small, should be treated as a
high-priority signal. Rapid sequences of transactions, repeated declines, or
multiple transactions from different countries within a short window are
velocity indicators that warrant escalation to a human investigator.

The model risk score is supporting evidence only. Never treat the score as a
final fraud determination and never invent transactions to fill gaps in history.

## Escalation and human review

Escalate every investigation to human review when evidence conflicts, when key
data is missing, or when policy passages do not clearly cover the observed
behavior. The investigator is responsible for the final case outcome. If policy
retrieval is unavailable, state that limitation explicitly in missing evidence
rather than guessing policy content.
