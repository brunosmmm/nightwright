- Every acceptance criterion has a test that fails if the criterion is broken. A criterion with
  no such test is `must_fix`. A `(post-merge)` criterion cannot be observed before merge and
  needs no test; the code it depends on is still covered by the other rules.
- A criterion whose only test would still pass with the behavior removed (tautology,
  over-mocking, asserting on the mock, no assertion) is `major`.
- Every edge and failure case of the change has a test: empty input, boundaries, error paths
  (every refusal the diff adds is one), permission and idempotency, and concurrency where the
  diff has any. An untested material one is `major` when it is behavior-bearing, `minor` when
  cosmetic.
- **Regression:** a removed test, or a visibly weakened assertion, without a justification in
  the spec is `must_fix`.
