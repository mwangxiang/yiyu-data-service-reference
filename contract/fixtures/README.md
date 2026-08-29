# Synthetic golden fixtures

Every record in this directory is invented for contract testing. Names such as
`Synthetic Demo Ledger`, `Example Cash`, and identifiers ending in `demo` or
`fixture` are deliberate signals that these are not user records.

`manifest.json` maps each fixture to the JSON Schema definition it must satisfy.
`protocol-cases.json` describes transport-level outcomes that JSON Schema alone
cannot express, including idempotency replay and stale-revision rejection.

No fixture value is a usable credential. The confirmation-token example is an
explicit non-secret placeholder accepted only by the fixture schema.

