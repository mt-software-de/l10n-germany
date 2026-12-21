# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

from cryptography.fernet import Fernet
from fints.client import NeedTANResponse, NeedVOPResponse
from fints.exceptions import FinTSClientError
from fints.segments.auth import HIVPP1, HKVPA1
from fints.types import SegmentSequence

from odoo import Command
from odoo.tools import config

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.base.tests.common import DISABLED_MAIL_CONTEXT

ORDER_MODULE = "odoo.addons.account_payment_order_fints.models.account_payment_order"

IBAN = "DE51201900030000463809"
# Any segment stands for the order
ORDER = HKVPA1(vop_id=b"order")
HITAN = b"HITAN:5:6:4+4++ref123+Bitte in der App freigeben'"


def need_tan(decoupled=True):
    """The bank asks to confirm: in the banking app, else with a typed TAN"""
    return NeedTANResponse(
        ORDER,
        SegmentSequence(HITAN).segments[0],
        "_continue_sepa_transfer",
        False,
        decoupled,
    )


def need_vop(*payees, report=None, notice=None):
    """The bank asks to confirm the result of the Verification of Payee: a
    payment status report with the result per payee, and the explanations of
    the results for the whole order"""
    if report is None:
        transactions = "".join(
            f"<TxInfAndSts><OrgnlEndToEndId>E2E{i}</OrgnlEndToEndId>"
            f"<TxSts>{result}</TxSts><OrgnlTxRef>"
            f"<Cdtr><Pty><Nm>Lieferant {i}</Nm></Pty></Cdtr>"
            "<CdtrAcct><Id><IBAN>DE02120300000000202051</IBAN></Id></CdtrAcct>"
            "</OrgnlTxRef></TxInfAndSts>"
            for i, result in enumerate(payees)
        )
        report = (
            '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.002.001.10">'
            "<CstmrPmtStsRpt><OrgnlGrpInfAndSts><GrpSts>RVMC</GrpSts>"
            "<StsRsnInf><AddtlInf>RVMC Der Name stimmt nahezu überein."
            "</AddtlInf></StsRsnInf></OrgnlGrpInfAndSts>"
            f"<OrgnlPmtInfAndSts>{transactions}</OrgnlPmtInfAndSts>"
            "</CstmrPmtStsRpt></Document>"
        ).encode()
    return NeedVOPResponse(
        HIVPP1(
            vop_id=b"vop-id",
            payment_status_report=report,
            manual_authorization_notice=notice,
        ),
        ORDER,
        "_continue_sepa_transfer",
    )


class FakeBank:
    """The bank behind FakePaymentClient: how it behaves, set by the tests,
    and what it was sent, checked by them"""

    def __init__(self):
        # Asks for a TAN when the dialog starts: need_tan(), else not
        self.init_tan = None
        # The result of the Verification of Payee it asks to confirm:
        # need_vop(), else all payees match and the order is executed
        self.vop = None
        # How it asks to confirm the order: in the banking app
        self.transfer_tan = need_tan()
        # The poll at which the order is confirmed in the banking app
        self.confirmed_at_poll = 1
        # Its answer to the confirmed order
        self.answer = [
            ("0020", "SEPA-Sammelüberweisung erfolgreich"),
            ("0900", "Freigabe erfolgreich"),
        ]
        # The seconds it announces to wait before the polls, if any, e.g.
        # SimpleNamespace(wait_before_first_poll=5, wait_before_next_poll=4)
        self.tan_mechanism = SimpleNamespace()
        # Rejects the order: its text, or the exception of the client
        self.error = None

        # What the clients sent
        self.pins = []
        self.transfers = []
        self.executed_vop_ids = []
        self.resumed_dialogs = []
        self.polls = 0


class FakePaymentClient:
    """Replaces the FinTS client of the provider"""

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
        self.bank.resumed_dialogs.append(dialog_data)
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
            SimpleNamespace(
                pain=pain_message.encode(),
                multiple=multiple,
                control_sum=control_sum,
                pain_descriptor=kwargs.get("pain_descriptor"),
            )
        )
        if isinstance(self.bank.error, Exception):
            raise self.bank.error
        if self.bank.error:
            raise FinTSClientError(self.bank.error)
        return self.bank.vop or self.bank.transfer_tan

    def approve_vop_response(self, challenge):
        self.bank.executed_vop_ids.append(challenge.vop_result.vop_id)
        return self.bank.transfer_tan

    def send_tan(self, challenge, tan):
        self.bank.polls += 1
        if self.bank.polls < self.bank.confirmed_at_poll:
            return need_tan()
        return SimpleNamespace(
            responses=[
                SimpleNamespace(code=code, text=text) for code, text in self.bank.answer
            ]
        )


class PaymentFintsCase(AccountTestInvoicingCommon):
    """A connected FinTS provider on the bank journal of a SEPA payment mode,
    two suppliers, and a fake bank in self.bank"""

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
        self.bank = FakeBank()

        def get_client(provider):
            # The PIN entered by the user, if it is not stored
            self.bank.pins.append(provider.env.context.get("fints_pin"))
            return FakePaymentClient(self.bank)

        patcher = mock.patch.object(
            type(self.provider), "_fints_get_client", get_client
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # The waiting for the confirmation in the banking app
        self.sleep = mock.Mock()
        patcher = mock.patch(ORDER_MODULE + ".time.sleep", self.sleep)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _order(self):
        """A generated payment order with one invoice per supplier: 42.00
        and 12.50 EUR"""
        action = None
        for partner, amount in zip(self.partners, (42.0, 12.5), strict=True):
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

    def _send(self, order):
        """Send the order, which opens the dialog of the next step"""
        return self._wizard(order.action_fints_send())

    def _wizard(self, action):
        self.assertEqual(action["res_model"], "account.payment.order.fints.wizard")
        return self.env[action["res_model"]].browse(action["res_id"])

    def assertSent(self, order):
        self.assertEqual(order.fints_state, "done")
        self.assertEqual(order.state, "uploaded")

    def assertFailed(self, order, message=None):
        """The failure is kept on the order, which can be sent again"""
        self.assertEqual(order.fints_state, "failed")
        self.assertEqual(order.state, "generated")
        if message:
            self.assertIn(message, order.fints_message)
