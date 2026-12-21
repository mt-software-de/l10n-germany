# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from base64 import b64decode

from odoo.tests import tagged
from odoo.tools import file_open

from .common import PaymentFintsCase, need_vop


@tagged("post_install", "-at_install")
class TestFintsVop(PaymentFintsCase):
    """The Verification of Payee: a payee whose name does not match is shown
    to the user, who executes the order anyway or cancels"""

    def test_execute(self):
        """The name of the second payee almost matches: the result is shown,
        the order is only executed on request"""
        order = self._order()
        self.bank.vop = need_vop("RCVC", "RVMC")
        wizard = self._send(order)
        self.assertEqual(wizard.step, "vop")
        self.assertIn("Lieferant 1", wizard.vop_result)
        self.assertIn("Der Name stimmt nahezu", wizard.vop_result)
        self.assertFalse(self.bank.executed_vop_ids)
        self.assertEqual(order.fints_state, "none")
        # The paused dialog includes the PIN: it is stored encrypted
        self.assertNotIn(b"dialog", b64decode(wizard.dialog_data))

        wizard.action_execute()
        self.assertEqual(self.bank.executed_vop_ids, [b"vop-id"])
        self.assertEqual(self.bank.resumed_dialogs, [b"dialog"])
        self.assertSent(order)
        # Removed with their use
        self.assertFalse(wizard.dialog_data or wizard.vop_data)

    def test_cancel(self):
        """Cancelled: nothing is executed, the order can be sent again"""
        order = self._order()
        self.bank.vop = need_vop("RVNM")
        self._send(order).action_cancel()
        self.assertFalse(self.bank.executed_vop_ids)
        self.assertEqual(order.fints_state, "none")
        self.assertEqual(order.state, "generated")

    def test_report_of_atruvia(self):
        """The payment status report of a Volksbank (Atruvia) shows the payee
        and the explanations of the bank"""
        order = self._order()
        sample = "account_payment_order_fints/tests/samples/pain002_rcvc.xml"
        with file_open(sample, "rb") as report:
            self.bank.vop = need_vop(report=report.read())
        wizard = self._send(order)
        self.assertIn("Max Mustermann", wizard.vop_result)
        self.assertIn("DE02120300000000202051", wizard.vop_result)
        self.assertIn("Name matches", wizard.vop_result)

    def test_notice_with_formatting(self):
        """The notice of the bank (GLS: the liability notice) keeps its
        formatting, anything else is removed"""
        order = self._order()
        self.bank.vop = need_vop(
            "RVNM",
            notice="<b>Haftungshinweis</b><br>Die Bank haftet nicht."
            "<script>alert(1)</script>",
        )
        wizard = self._send(order)
        self.assertIn("<b>Haftungshinweis</b>", wizard.vop_result)
        self.assertNotIn("&lt;b&gt;", wizard.vop_result)
        self.assertNotIn("<script>", wizard.vop_result)
