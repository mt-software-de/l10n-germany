# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from fints.exceptions import FinTSClientPINError

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import PaymentFintsCase, need_vop


@tagged("post_install", "-at_install")
class TestFintsSecurity(PaymentFintsCase):
    """Who can send, the PIN which is not stored or rejected, and what a user
    can not forge in the dialog"""

    def test_accountant_can_not_send(self):
        order = self._order()
        accountant = new_test_user(
            self.env,
            login="fints_payment_accountant",
            groups="account.group_account_user,"
            "account_payment_order.group_account_payment",
            company_id=self.company.id,
        )
        with self.assertRaises(AccessError):
            order.with_user(accountant).action_fints_send()

    def test_pin_not_stored(self):
        """Without the stored PIN, it is asked for first, and passed on in the
        context until the order is confirmed, never stored"""
        order = self._order()
        self.provider.sudo().fints_pin_encrypted = False
        self.bank.confirmed_at_poll = 30
        wizard = self._send(order)
        self.assertEqual(wizard.step, "login")
        self.assertTrue(wizard.fints_ask_pin)
        self.assertFalse(wizard.fints_ask_login)
        with self.assertRaisesRegex(UserError, "Enter the PIN"):
            wizard.action_send()
        self.assertFalse(self.bank.transfers)

        tan_wizard = self._wizard(wizard.with_context(fints_pin="4321").action_send())
        self.assertEqual(tan_wizard.step, "tan")
        # Shown again from the context, which the buttons pass on
        tan_wizard = tan_wizard.with_context(fints_pin="4321")
        self.assertEqual(tan_wizard.fints_pin, "4321")
        self.bank.confirmed_at_poll = 26
        tan_wizard.action_confirm()
        self.assertSent(order)
        self.assertEqual(self.bank.pins, ["4321", "4321"])
        self.assertFalse(self.provider.sudo().fints_pin_encrypted)

    def test_entered_pin_rejected(self):
        """A rejected PIN entered by the user does not disconnect the
        provider, as it is not tried again automatically"""
        order = self._order()
        self.provider.sudo().fints_pin_encrypted = False
        self.bank.error = FinTSClientPINError("9910 PIN falsch")
        action = order.with_context(fints_pin="wrong").action_fints_send()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertFailed(order)
        self.assertEqual(self.provider.fints_state, "connected")

        # Sent again: the next step is shown, not the failure
        self.bank.error = None
        self.bank.vop = need_vop("RVNA")
        wizard = self._send(order.with_context(fints_pin="right"))
        self.assertEqual(wizard.step, "vop")
        self.assertEqual(order.fints_state, "none")
        self.assertFalse(order.fints_message)

    def test_stored_pin_rejected(self):
        """A rejected stored PIN disconnects the provider, so that the
        scheduled pull of the statements does not try it again and lock the
        access"""
        order = self._order()
        self.bank.error = FinTSClientPINError("9910 PIN falsch")
        action = order.action_fints_send()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertFailed(order)
        self.assertEqual(self.provider.fints_state, "disconnected")

    def test_forged_confirmation(self):
        """Whether a TAN or a poll of the banking app is sent, and the step,
        are only taken from the server"""
        order = self._order()
        self.bank.confirmed_at_poll = 30
        wizard = self._send(order)
        with self.assertRaisesRegex(UserError, "invalid"):
            wizard.copy({"decoupled": False}).action_confirm()
        # Back to the verification, to execute the order a second time
        with self.assertRaisesRegex(UserError, "invalid"):
            wizard.copy({"step": "vop"}).action_execute()
        self.assertFalse(self.bank.resumed_dialogs)

    def test_forged_vop_result(self):
        """The result of the Verification of Payee to confirm is signed"""
        order = self._order()
        self.bank.vop = need_vop("RVMC")
        wizard = self._send(order)
        wizard.vop_data = b"Zm9yZ2Vk"
        with self.assertRaises(UserError):
            wizard.action_execute()
        self.assertFalse(self.bank.executed_vop_ids)
