# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import time

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import PaymentFintsCase


@tagged("post_install", "-at_install")
class TestFintsSend(PaymentFintsCase):
    """Sending an order whose payees match: what the bank gets, and what its
    answer means for the order"""

    def test_send(self):
        """The order is sent as one batch, confirmed in the banking app while
        the request waits, and set to uploaded"""
        order = self._order()
        self.assertEqual(order.fints_provider_id, self.provider)
        self.bank.confirmed_at_poll = 2
        action = order.action_fints_send()
        self.assertEqual(action["params"]["type"], "success")
        self.assertSent(order)
        self.assertIn("0020", order.fints_message)
        self.assertEqual(self.bank.polls, 2)

        (transfer,) = self.bank.transfers
        self.assertTrue(transfer.multiple)
        self.assertEqual(str(transfer.control_sum), "54.50")
        self.assertEqual(
            transfer.pain_descriptor, "urn:iso:std:iso:20022:tech:xsd:pain.001.001.09"
        )
        self.assertIn(b"pain.001.001.09", transfer.pain)
        # "As soon as possible": banks reject a requested execution date
        self.assertIn(b"<Dt>1999-01-01</Dt>", transfer.pain)
        today = time.strftime("%Y-%m-%d").encode()
        self.assertNotIn(today, transfer.pain.split(b"<PmtInf>")[1])
        # Executed with the check of the payees, not approved after it
        self.assertFalse(self.bank.executed_vop_ids)

    def test_accepted(self):
        """Some banks only answer that they accepted the confirmed order"""
        order = self._order()
        self.bank.answer = [("0010", "Der Auftrag wurde entgegengenommen.")]
        order.action_fints_send()
        self.assertSent(order)

    def test_not_answered(self):
        """Without an answer saying so, the order is not taken as sent"""
        order = self._order()
        self.bank.answer = [("3076", "Keine starke Authentifizierung erforderlich.")]
        order.action_fints_send()
        self.assertFailed(order, "3076")

    def test_rejected(self):
        """The error of the bank is shown and kept on the order, until it is
        reset"""
        order = self._order()
        self.bank.error = "9010 Auftrag abgelehnt"
        action = order.action_fints_send()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertFailed(order, "9010")
        order.action_fints_reset()
        self.assertEqual(order.fints_state, "none")

    def test_sent_once(self):
        order = self._order()
        order.action_fints_send()
        with self.assertRaises(UserError):
            order.action_fints_send()

    def test_provider_not_connected(self):
        order = self._order()
        self.provider.fints_state = "disconnected"
        with self.assertRaises(UserError):
            order.action_fints_send()

    def test_instant_transfer(self):
        """Instant transfers are not sent in a credit transfer order, the
        banks reject them"""
        order = self._order()
        order.payment_line_ids[0].local_instrument = "INST"
        with self.assertRaisesRegex(UserError, "Instant transfers"):
            order.action_fints_send()
        self.assertFalse(self.bank.transfers)
