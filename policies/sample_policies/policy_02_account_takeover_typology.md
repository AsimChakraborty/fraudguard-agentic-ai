# FraudGuard Synthetic Policy 02 — Account Takeover Typology

This document is a synthetic fraud typology reference for portfolio
demonstration only. All examples are fictional.

## Account takeover indicators

Account takeover often combines a new device identifier, a new country, a new
payment channel, and merchant categories the customer has not used before.
When several of these indicators appear together on a high-value transaction,
treat the pattern as a possible account takeover hypothesis rather than a
confirmed finding.

Support the hypothesis with comparison metrics from the customer's history. If
the customer has fewer than three baseline transactions, note that the baseline
is insufficient and avoid overstating statistical confidence.

## Card testing and small-value probes

Card testing typically appears as many small transactions across different
merchants or devices in a short period, sometimes followed by a larger purchase.
Look at aggregate counts, distinct merchant counts, and unusual channel or
country combinations. Card testing hypotheses should cite the comparison and
aggregate evidence references produced by deterministic tools.

## Escalation and human review

Possible account takeover and card testing always require human review before
any customer-impacting action. Automated investigation supports the reviewer; it
does not block cards, reverse payments, or notify customers. Include limitations,
missing evidence, and the mandatory preliminary-investigation disclaimer in every
report.
