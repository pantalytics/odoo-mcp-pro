# ADR 0007: An answer is read back from Odoo, and money and stock move once

- Status: Proposed
- Date: 2026-12-24
- Scope: `method_execute`, `payment_register`, `record_update`, `records_update`,
  `record_import` (`tools/method_outcome.py`, `wizard_outcome.py`,
  `wizard_payment.py`, `not_saved.py`, `import_ids.py`)

## Context

Odoo answers a method or a write with success when nothing happened, and does
some work a second time when asked twice. Its screen protects a person from
both: it hides Apply on a count that is done, warns about payments in progress
and shows a banner on a duplicate bill. Over the API none of that is seen.

## Decision

1. **The answer says what the records show.** Status fields are read before and
   after. A failed read is said; it never fails a call that has already run.
2. **The same action twice is recognised from Odoo's own state**, not from
   anything this server remembers (ADR 0001): payments in process, a count that
   is not set, `duplicated_ref_ids`, existing credit notes, more than one due date.
3. **A second time that can be meant is confirmed with a number that the action
   itself changes** (`paid_before`, `credit_notes_before`). Repeating the
   confirmed call is refused again, so a retry after a timeout is safe. The number
   is in the refusal, so it proves the assistant read it, not that a person agreed;
   the refusal therefore asks to confirm with the user.
4. Every field is looked up first. An Odoo without it has nothing to check. Where
   the earlier payments cannot be read, the payment goes on and the answer says so.
5. Check and call are one step under the connection's lock.

## Consequences

- A method with ids costs two extra reads.
- Two calls at the same moment through one server run one after the other. Through
  two servers both can pass the check; the answer then names the other payment.
- A payment made without the register-payment wizard (`account.payment` by hand)
  is not checked.
