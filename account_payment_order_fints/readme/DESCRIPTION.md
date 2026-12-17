Sends the SEPA credit transfers of a payment order directly to the bank via FinTS, with the bank connection of
`account_statement_import_online_fints` (no third party service).

- The generated pain.001 goes to the bank as one order (several payments: HKCCM, one payment: HKCCS).
- Verification of Payee (VoP): the bank checks the name of every payee. If all names match, the payments are executed
  right away; otherwise the result is shown per payee, with the explanation of the bank, and the payments are only
  executed on request.
- The payments are confirmed once, in the banking app (decoupled) or with a TAN. A bank which asks to confirm the
  access when the connection starts gets this confirmation first.
- Without a stored PIN or login, sending asks for it, and it is only used for this order.
- On success the order is set to _File Successfully Uploaded_.

The Verification of Payee, including the poll of its result, and the status poll of a confirmation in the banking app
come from [fints-oca](https://pypi.org/project/fints-oca/), the fork of python-fints which
`account_statement_import_online_fints` uses.
