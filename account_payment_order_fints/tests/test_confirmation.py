# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from base64 import b64decode
from types import SimpleNamespace

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import PaymentFintsCase, need_tan


@tagged("post_install", "-at_install")
class TestFintsConfirmation(PaymentFintsCase):
    """How the bank asks to confirm: in the banking app or with a TAN, for
    the order or already when the dialog starts"""

    def test_app_wait_of_bank(self):
        """The bank announces how long to wait before the first and the
        following polls of the banking app, an earlier one it rejects"""
        order = self._order()
        self.bank.confirmed_at_poll = 3
        self.bank.tan_mechanism = SimpleNamespace(
            wait_before_first_poll=5, wait_before_next_poll=4
        )
        order.action_fints_send()
        self.assertSent(order)
        waited = [call.args[0] for call in self.sleep.call_args_list]
        self.assertEqual(waited, [5, 4, 4])

    def test_app_confirmed_later(self):
        """Not confirmed while the request waits: the user confirms later,
        which polls again in the paused dialog"""
        order = self._order()
        self.bank.confirmed_at_poll = 30
        wizard = self._send(order)
        self.assertEqual(wizard.step, "tan")
        self.assertTrue(wizard.decoupled)
        self.assertEqual(order.fints_state, "confirmation")
        # 75 seconds, every 3 seconds
        self.assertEqual(self.bank.polls, 25)
        # The paused dialog includes the PIN: it is stored encrypted
        self.assertNotIn(b"dialog", b64decode(wizard.dialog_data))

        self.bank.confirmed_at_poll = 26
        wizard.action_confirm()
        self.assertSent(order)
        self.assertEqual(self.bank.resumed_dialogs, [b"dialog"])
        # The paused dialog is removed with its use
        self.assertFalse(wizard.dialog_data)
        with self.assertRaisesRegex(UserError, "invalid"):
            wizard.action_confirm()

    def test_photo_tan(self):
        """A TAN request with a picture (Smart-TAN photo, photoTAN) shows the
        picture to scan and asks for the TAN, without polling"""
        order = self._order()
        self.bank.transfer_tan = need_tan(decoupled=False)
        self.bank.transfer_tan.challenge_matrix = ("image/png", b"PNG picture")
        wizard = self._send(order)
        self.assertEqual(wizard.step, "tan")
        self.assertFalse(wizard.decoupled)
        self.assertEqual(b64decode(wizard.challenge_image), b"PNG picture")
        self.assertEqual(self.bank.polls, 0)

    def test_tan_at_dialog_start(self):
        """The bank asks for a TAN when the dialog starts: it is asked for
        first, then the order is sent in the same dialog"""
        order = self._order()
        self.bank.init_tan = need_tan(decoupled=False)
        wizard = self._send(order)
        self.assertEqual(wizard.step, "init")
        self.assertFalse(wizard.decoupled)
        self.assertFalse(self.bank.transfers)

        wizard.tan = "123456"
        wizard.action_confirm()
        self.assertEqual(self.bank.resumed_dialogs, [b"dialog"])
        self.assertEqual(len(self.bank.transfers), 1)
        self.assertSent(order)
