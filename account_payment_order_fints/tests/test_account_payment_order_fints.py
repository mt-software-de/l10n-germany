# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import time
from base64 import b64decode
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

from cryptography.fernet import Fernet
from fints.client import NeedTANResponse, NeedVOPResponse
from fints.exceptions import FinTSClientError, FinTSClientPINError
from fints.segments.auth import HIVPP1, HKVPA1
from fints.types import SegmentSequence

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import config, file_open

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.base.tests.common import DISABLED_MAIL_CONTEXT

IBAN = "DE51201900030000463809"
# Any segment stands for the order
ORDER = HKVPA1(vop_id=b"order")
HITAN = b"HITAN:5:6:4+4++ref123+Bitte in der App freigeben'"


def _sample(name):
    with file_open("account_payment_order_fints/tests/samples/" + name, "rb") as sample:
        return sample.read()


def _need_tan(command_seg):
    return NeedTANResponse(
        command_seg,
        SegmentSequence(HITAN).segments[0],
        "_continue_sepa_transfer",
        False,
        True,
    )


class FakePaymentClient:
    """Bank of the order tests, configured by the test"""

    def __init__(self, bank):
        self.bank = bank
        self.tan_segment_types = frozenset()
        self.init_tan_response = bank.init_tan

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @contextmanager
    def resume_dialog(self, dialog_data):
        self.bank.resumed.append(dialog_data)
        yield self

    def pause_dialog(self):
        return b"dialog"

    def deconstruct(self, including_private=False):
        return b"client"

    def get_sepa_accounts(self):
        return [SimpleNamespace(iban=IBAN)]

    def get_tan_mechanisms(self):
        return {"942": self.bank.tan_mechanism}

    def get_current_tan_mechanism(self):
        return "942"

    def sepa_transfer(
        self, account, pain_message, multiple=False, control_sum=None, **kwargs
    ):
        self.bank.transfers.append(
            (
                pain_message.encode(),
                multiple,
                control_sum,
                kwargs.get("pain_descriptor"),
            )
        )
        if isinstance(self.bank.error, Exception):
            raise self.bank.error
        if self.bank.error:
            raise FinTSClientError(self.bank.error)
        # The result of a mismatch, a full match is executed right away
        return self.bank.vop or _need_tan(ORDER)

    def approve_vop_response(self, challenge):
        self.bank.executed.append(challenge.vop_result.vop_id)
        return _need_tan(challenge.command_seg)

    def send_tan(self, challenge, tan):
        self.bank.polls += 1
        if self.bank.polls < self.bank.confirm_after:
            return _need_tan(challenge.command_seg)
        return SimpleNamespace(
            responses=[
                SimpleNamespace(code=code, text=text) for code, text in self.bank.answer
            ]
        )


@tagged("post_install", "-at_install")
class TestAccountPaymentOrderFints(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, **DISABLED_MAIL_CONTEXT))
        # The client state is stored encrypted
        previous = config.options.get("fints_encryption_key")
        config.options["fints_encryption_key"] = Fernet.generate_key().decode()
        cls.addClassCleanup(
            config.options.__setitem__, "fints_encryption_key", previous
        )
        cls.env.user.groups_id += cls.env.ref(
            "account_payment_order.group_account_payment"
        )
        # The company of the test is in USD, the transfers in EUR
        cls.eur = cls.setup_other_currency("EUR")
        cls.company = cls.env.company
        # pain.001.001.09 requires the city and country of the debtor
        cls.company.partner_id.write(
            {
                "country_id": cls.env.ref("base.de").id,
                "city": "Hamburg",
                "zip": "22767",
                "street": "Große Freiheit 1",
            }
        )
        cls.expense = cls.company_data["default_account_expense"]
        payable = cls.company_data["default_account_payable"]
        bank = cls.env["res.bank"].create(
            {"name": "Hamburger Volksbank", "bic": "GENODEF1HH2"}
        )
        company_bank = cls.env["res.partner.bank"].create(
            {
                "acc_number": IBAN,
                "bank_id": bank.id,
                "partner_id": cls.company.partner_id.id,
                "company_id": cls.company.id,
            }
        )
        method = cls.env.ref(
            "account_banking_sepa_credit_transfer.sepa_credit_transfer"
        )
        method.pain_version = "pain.001.001.09"
        cls.journal = cls.company_data["default_journal_bank"]
        cls.journal.write(
            {
                "bank_account_id": company_bank.id,
                "bank_statements_source": "online",
                "outbound_payment_method_line_ids": [
                    Command.create(
                        {
                            "payment_method_id": method.id,
                            "payment_account_id": cls.env["account.chart.template"]
                            .ref("account_journal_payment_credit_account_id")
                            .id,
                        }
                    )
                ],
            }
        )
        cls.payment_mode = cls.env["account.payment.mode"].create(
            {
                "name": "SEPA via FinTS",
                "company_id": cls.company.id,
                "payment_method_id": method.id,
                "bank_account_link": "fixed",
                "fixed_journal_id": cls.journal.id,
            }
        )
        cls.provider = cls.env["online.bank.statement.provider"].create(
            {
                "service": "fints",
                "journal_id": cls.journal.id,
                "company_id": cls.company.id,
                "api_base": "https://fints.example.com/",
                "username": "user",
            }
        )
        # Stands for the encrypted PIN, the client is mocked
        cls.provider.sudo().fints_pin_encrypted = "encrypted-pin"
        cls.provider.fints_state = "connected"
        cls.partners = cls.env["res.partner"]
        for name, iban in (
            ("Lieferant Eins", "DE02120300000000202051"),
            ("Lieferant Zwei", "DE02500105170137075030"),
        ):
            partner = cls.env["res.partner"].create(
                {"name": name, "company_id": cls.company.id}
            )
            partner.with_company(cls.company).property_account_payable_id = payable
            cls.env["res.partner.bank"].create(
                {
                    "acc_number": iban,
                    "partner_id": partner.id,
                    "bank_id": bank.id,
                    "allow_out_payment": True,
                }
            )
            cls.partners |= partner

    def setUp(self):
        super().setUp()
        self.bank = SimpleNamespace(
            vop=None,
            error=None,
            transfers=[],
            executed=[],
            resumed=[],
            polls=0,
            confirm_after=1,
            # Answer of the bank to the confirmed order
            answer=[
                ("0020", "SEPA-Sammelüberweisung erfolgreich"),
                ("0900", "Freigabe erfolgreich"),
            ],
            # Parameters of the TAN method, without waiting times of polls
            tan_mechanism=SimpleNamespace(),
            # TAN request of the start of the dialog, if any
            init_tan=None,
            # PIN entered by the user, per client
            pins=[],
        )

        def get_client(provider):
            self.bank.pins.append(provider.env.context.get("fints_pin"))
            return FakePaymentClient(self.bank)

        patcher = mock.patch.object(
            type(self.provider), "_fints_get_client", get_client
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sleep = mock.Mock()
        patcher = mock.patch(
            "odoo.addons.account_payment_order_fints.models."
            "account_payment_order.time.sleep",
            self.sleep,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _order(self, amounts=(42.0, 12.5)):
        """A generated payment order with one invoice per partner"""
        action = None
        for partner, amount in zip(self.partners, amounts, strict=True):
            invoice = self.env["account.move"].create(
                {
                    "move_type": "in_invoice",
                    "partner_id": partner.id,
                    "ref": f"R-{partner.id}",
                    "invoice_date": time.strftime("%Y-%m-%d"),
                    "currency_id": self.eur.id,
                    "payment_mode_id": self.payment_mode.id,
                    "partner_bank_id": partner.bank_ids.id,
                    "company_id": self.company.id,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "name": "Service",
                                "account_id": self.expense.id,
                                "price_unit": amount,
                                "quantity": 1,
                                "tax_ids": [Command.clear()],
                            }
                        )
                    ],
                }
            )
            invoice.action_post()
            action = invoice.create_account_payment_line()
        order = self.env["account.payment.order"].browse(action["res_id"])
        order.draft2open()
        order.open2generated()
        return order

    @staticmethod
    def _vop(status, tx_statuses=None, report=None):
        """The result of the Verification of Payee the bank returns for a
        mismatch: a payment status report with the result per payee, and the
        explanations of the results for the whole order, as Atruvia sends it"""
        tx_statuses = tx_statuses or [status]
        if report is None:
            transactions = "".join(
                f"<TxInfAndSts><OrgnlEndToEndId>E2E{i}</OrgnlEndToEndId>"
                f"<TxSts>{tx_status}</TxSts><OrgnlTxRef>"
                f"<Cdtr><Pty><Nm>Lieferant {i}</Nm></Pty></Cdtr>"
                "<CdtrAcct><Id><IBAN>DE02120300000000202051</IBAN></Id></CdtrAcct>"
                "</OrgnlTxRef></TxInfAndSts>"
                for i, tx_status in enumerate(tx_statuses)
            )
            report = (
                '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.002.001.10">'
                f"<CstmrPmtStsRpt><OrgnlGrpInfAndSts><GrpSts>{status}</GrpSts>"
                "<StsRsnInf><AddtlInf>RVMC Der Name stimmt nahezu überein."
                "</AddtlInf></StsRsnInf></OrgnlGrpInfAndSts>"
                f"<OrgnlPmtInfAndSts>{transactions}</OrgnlPmtInfAndSts>"
                "</CstmrPmtStsRpt></Document>"
            ).encode()
        return NeedVOPResponse(
            HIVPP1(vop_id=b"vop-id", payment_status_report=report),
            ORDER,
            "_continue_sepa_transfer",
        )

    def _wizard(self, action):
        self.assertEqual(action["res_model"], "account.payment.order.fints.wizard")
        return self.env[action["res_model"]].browse(action["res_id"])

    # Order

    def test_send_match_confirm(self):
        """All payees match: the order is executed right away, the request
        waits for the confirmation in the app and sets the order to
        uploaded"""
        order = self._order()
        self.assertEqual(order.fints_provider_id, self.provider)
        self.bank.confirm_after = 2
        action = order.action_fints_send()
        self.assertEqual(action["params"]["type"], "success")
        pain, multiple, control_sum, descriptor = self.bank.transfers[0]
        self.assertIn(b"pain.001.001.09", pain)
        self.assertTrue(multiple)
        self.assertEqual(str(control_sum), "54.50")
        self.assertEqual(descriptor, "urn:iso:std:iso:20022:tech:xsd:pain.001.001.09")
        # Executed with the check, not approved after it
        self.assertFalse(self.bank.executed)
        self.assertEqual(self.bank.polls, 2)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(order.fints_state, "done")
        self.assertEqual(order.state, "uploaded")
        self.assertIn("0020", order.fints_message)

    def test_send_accepted(self):
        """Some banks only answer that they accepted the confirmed order"""
        order = self._order()
        self.bank.answer = [("0010", "Der Auftrag wurde entgegengenommen.")]
        order.action_fints_send()
        self.assertEqual(order.fints_state, "done")
        self.assertEqual(order.state, "uploaded")

    def test_send_not_answered(self):
        """Without an answer saying so, the order is not taken as sent"""
        order = self._order()
        self.bank.answer = [("3076", "Keine starke Authentifizierung erforderlich.")]
        order.action_fints_send()
        self.assertEqual(order.fints_state, "failed")
        self.assertEqual(order.state, "generated")

    def test_send_confirm_wait_of_bank(self):
        """The bank announces how long to wait before the first and the
        following polls of the confirmation, an earlier one it rejects"""
        order = self._order()
        self.bank.confirm_after = 3
        self.bank.tan_mechanism = SimpleNamespace(
            wait_before_first_poll=5, wait_before_next_poll=4
        )
        order.action_fints_send()
        self.assertEqual(order.fints_state, "done")
        self.assertEqual(
            [call.args for call in self.sleep.call_args_list], [(5,), (4,), (4,)]
        )

    def test_send_confirm_later(self):
        """Not confirmed while the request waits: the user confirms later,
        the confirmation is polled again in the resumed dialog"""
        order = self._order()
        self.bank.confirm_after = 30
        wizard = self._wizard(order.action_fints_send())
        self.assertEqual(wizard.step, "tan")
        self.assertTrue(wizard.decoupled)
        self.assertEqual(order.fints_state, "confirmation")
        self.assertEqual(self.bank.polls, 25)
        # The paused dialog includes the PIN: stored encrypted, removed
        # with its use
        self.assertNotIn(b"dialog", b64decode(wizard.dialog_data))
        wizard.action_confirm()
        self.assertEqual(order.state, "uploaded")
        self.assertEqual(self.bank.resumed, [b"dialog"])
        self.assertFalse(wizard.dialog_data)
        with self.assertRaisesRegex(UserError, "invalid"):
            wizard.action_confirm()

    def test_forged_tan_wizard(self):
        """Whether the TAN or a poll of the app is sent, and the step, are
        only taken from the server"""
        order = self._order()
        self.bank.confirm_after = 30
        wizard = self._wizard(order.action_fints_send())
        with self.assertRaisesRegex(UserError, "invalid"):
            wizard.copy({"decoupled": False}).action_confirm()
        # Back to the verification, to execute the order a second time
        with self.assertRaisesRegex(UserError, "invalid"):
            wizard.copy({"step": "vop"}).action_execute()
        self.assertEqual(self.bank.resumed, [])

    def test_send_photo_tan(self):
        """A TAN request with a picture (Smart-TAN photo, photoTAN) shows the
        picture to scan, and asks for the TAN"""
        order = self._order()
        response = _need_tan(None)
        response.decoupled = False
        response.challenge_matrix = ("image/png", b"PNG picture")
        with mock.patch.object(
            FakePaymentClient, "sepa_transfer", return_value=response
        ):
            wizard = self._wizard(order.action_fints_send())
        self.assertEqual(wizard.step, "tan")
        self.assertFalse(wizard.decoupled)
        self.assertEqual(b64decode(wizard.challenge_image), b"PNG picture")
        self.assertEqual(self.bank.polls, 0)

    def test_send_access_tan(self):
        """The bank asks for a TAN when the dialog starts: it is asked for
        first, then the payments are sent in the same dialog"""
        order = self._order()
        self.bank.init_tan = _need_tan(None)
        self.bank.init_tan.decoupled = False
        self.bank.confirm_after = 2
        wizard = self._wizard(order.action_fints_send())
        self.assertEqual(wizard.step, "init")
        self.assertFalse(wizard.decoupled)
        self.assertFalse(self.bank.transfers)
        self.assertEqual(self.bank.polls, 0)
        wizard.tan = "123456"
        wizard.action_confirm()
        self.assertEqual(self.bank.resumed, [b"dialog"])
        self.assertEqual(len(self.bank.transfers), 1)
        self.assertEqual(order.state, "uploaded")

    def test_send_asap_date(self):
        """Transfers are sent "as soon as possible" (1999-01-01), banks
        reject a requested execution date for HKCCS/HKCCM"""
        order = self._order()
        order.action_fints_send()
        pain = self.bank.transfers[0][0]
        self.assertIn(b"<Dt>1999-01-01</Dt>", pain)
        self.assertNotIn(time.strftime("%Y-%m-%d").encode(), pain.split(b"<PmtInf>")[1])

    def test_send_mismatch_execute(self):
        """A payee name almost matches: the result is shown, the order is only
        executed on request"""
        order = self._order()
        self.bank.vop = self._vop("RVMC", ["RCVC", "RVMC"])
        wizard = self._wizard(order.action_fints_send())
        self.assertEqual(wizard.step, "vop")
        self.assertFalse(self.bank.executed)
        self.assertIn("Lieferant 1", wizard.vop_result)
        self.assertIn("Der Name stimmt nahezu", wizard.vop_result)
        self.assertEqual(order.fints_state, "none")
        self.assertNotIn(b"dialog", b64decode(wizard.dialog_data))
        wizard.action_execute()
        self.assertEqual(self.bank.executed, [b"vop-id"])
        self.assertEqual(self.bank.resumed, [b"dialog"])
        self.assertEqual(order.state, "uploaded")
        self.assertFalse(wizard.dialog_data or wizard.vop_data)

    def test_send_mismatch_cancel(self):
        order = self._order()
        self.bank.vop = self._vop("RVNM")
        wizard = self._wizard(order.action_fints_send())
        wizard.action_cancel()
        self.assertFalse(self.bank.executed)
        self.assertEqual(order.fints_state, "none")
        self.assertEqual(order.state, "generated")

    def test_send_error(self):
        """An error of the bank is kept on the order, nothing is booked"""
        order = self._order()
        self.bank.error = "9010 Auftrag abgelehnt"
        action = order.action_fints_send()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertEqual(order.fints_state, "failed")
        self.assertIn("9010", order.fints_message)
        self.assertEqual(order.state, "generated")
        order.action_fints_reset()
        self.assertEqual(order.fints_state, "none")

    def test_send_once(self):
        order = self._order()
        order.action_fints_send()
        with self.assertRaises(UserError):
            order.action_fints_send()

    def test_send_not_connected(self):
        order = self._order()
        self.provider.fints_state = "disconnected"
        with self.assertRaises(UserError):
            order.action_fints_send()

    def test_send_pin_not_stored(self):
        """Without the stored PIN, it is asked for first, and passed on in the
        context until the order is confirmed, never stored"""
        order = self._order()
        self.provider.sudo().fints_pin_encrypted = False
        self.bank.confirm_after = 30
        wizard = self._wizard(order.action_fints_send())
        self.assertEqual(wizard.step, "login")
        self.assertTrue(wizard.fints_ask_pin)
        self.assertFalse(wizard.fints_ask_login)
        with self.assertRaisesRegex(UserError, "Enter the PIN"):
            wizard.action_send()
        self.assertFalse(self.bank.transfers)
        wizard = wizard.with_context(fints_pin="4321")
        tan_wizard = self._wizard(wizard.action_send())
        self.assertEqual(tan_wizard.step, "tan")
        # Shown again from the context, which the buttons pass on
        self.assertEqual(tan_wizard.with_context(fints_pin="4321").fints_pin, "4321")
        tan_wizard.with_context(fints_pin="4321").action_confirm()
        self.assertEqual(order.state, "uploaded")
        self.assertEqual(self.bank.pins, ["4321", "4321"])
        self.assertFalse(self.provider.sudo().fints_pin_encrypted)

    def test_send_entered_pin_rejected(self):
        """A rejected PIN entered by the user does not disconnect the
        provider, it is not tried again automatically"""
        order = self._order()
        self.provider.sudo().fints_pin_encrypted = False
        self.bank.error = FinTSClientPINError("9910 PIN falsch")
        action = order.with_context(fints_pin="wrong").action_fints_send()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertEqual(order.fints_state, "failed")
        self.assertEqual(self.provider.fints_state, "connected")
        # Sent again: the result of the check is shown, not the failure
        self.bank.error = None
        self.bank.vop = self._vop("RVNA")
        wizard = self._wizard(order.with_context(fints_pin="right").action_fints_send())
        self.assertEqual(wizard.step, "vop")
        self.assertEqual(order.fints_state, "none")
        self.assertFalse(order.fints_message)

    def test_send_pin_rejected(self):
        """A rejected PIN disconnects the provider, so that the scheduled pull
        of the statements does not try it again and lock the access"""
        order = self._order()
        self.bank.error = FinTSClientPINError("9910 PIN falsch")
        action = order.action_fints_send()
        self.assertEqual(action["params"]["type"], "danger")
        self.assertEqual(order.fints_state, "failed")
        self.assertEqual(self.provider.fints_state, "disconnected")
        self.assertEqual(order.state, "generated")

    def test_send_instant_transfer(self):
        """Instant transfers are not sent in a credit transfer order, the
        banks reject them"""
        order = self._order()
        order.payment_line_ids[0].local_instrument = "INST"
        with self.assertRaisesRegex(UserError, "Instant transfers"):
            order.action_fints_send()
        self.assertFalse(self.bank.transfers)

    def test_forged_wizard(self):
        order = self._order()
        self.bank.vop = self._vop("RVMC")
        wizard = self._wizard(order.action_fints_send())
        wizard.vop_data = b"Zm9yZ2Vk"
        with self.assertRaises(UserError):
            wizard.action_execute()
        self.assertFalse(self.bank.executed)

    def test_accountant_cannot_send(self):
        order = self._order()
        accountant = self.env["res.users"].create(
            {
                "name": "Accountant",
                "login": "fints_payment_accountant",
                "company_id": self.company.id,
                "company_ids": [Command.set(self.company.ids)],
                "groups_id": [
                    Command.set(
                        (
                            self.env.ref("account.group_account_user")
                            + self.env.ref(
                                "account_payment_order.group_account_payment"
                            )
                        ).ids
                    )
                ],
            }
        )
        with self.assertRaises(AccessError):
            order.with_user(accountant).action_fints_send()

    def test_send_mismatch_atruvia(self):
        """The payment status report of the Volksbank (Atruvia) shows the
        payee and the explanations of the bank"""
        order = self._order()
        self.bank.vop = self._vop("RVMC", report=_sample("pain002_rcvc.xml"))
        wizard = self._wizard(order.action_fints_send())
        self.assertIn("Max Mustermann", wizard.vop_result)
        self.assertIn("DE02120300000000202051", wizard.vop_result)
        self.assertIn("Name matches", wizard.vop_result)
