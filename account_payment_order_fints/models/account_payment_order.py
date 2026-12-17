# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import time
from decimal import Decimal

from fints.client import NeedTANResponse, NeedVOPResponse
from fints.exceptions import (
    FinTSClientError,
    FinTSClientPINError,
    FinTSClientTemporaryAuthError,
    FinTSSCARequiredError,
)
from lxml import etree

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

# OCA pain versions the bank gets as SEPA descriptor
PAIN_URN = "urn:iso:std:iso:20022:tech:xsd:"
# Seconds a request waits for the confirmation in the banking app, polling
# every FINTS_CONFIRMATION_INTERVAL seconds, unless the bank announces how
# long to wait before a poll. The bank cancels the confirmation if the dialog
# idles (Atruvia: 9941/3999 "Direktfreigabe abgebrochen" after less than 2
# minutes), so it has to be polled right away. Below limit_time_real (120 s
# by default).
FINTS_CONFIRMATION_WAIT = 75
FINTS_CONFIRMATION_INTERVAL = 3
# Requested execution date of transfers which are not scheduled ("as soon as
# possible"), as required by Die Deutsche Kreditwirtschaft. Other dates are
# rejected for HKCCS/HKCCM (Atruvia: 9210 "Angabe eines Ausführungsdatums
# nicht zugelassen"), scheduled transfers would need HKCSE/HKCME.
FINTS_ASAP_DATE = "1999-01-01"


class AccountPaymentOrder(models.Model):
    _inherit = "account.payment.order"

    fints_provider_id = fields.Many2one(
        comodel_name="online.bank.statement.provider",
        compute="_compute_fints_provider_id",
        string="FinTS Provider",
    )
    fints_state = fields.Selection(
        selection=[
            ("none", "Not Sent"),
            ("confirmation", "Confirmation Pending"),
            ("done", "Sent to the Bank"),
            ("failed", "Failed"),
        ],
        string="FinTS",
        default="none",
        readonly=True,
        copy=False,
        tracking=True,
    )
    fints_message = fields.Text(readonly=True, copy=False)
    fints_payment_method_code = fields.Char(related="payment_method_id.code")

    @api.depends("journal_id", "company_id")
    def _compute_fints_provider_id(self):
        Provider = self.env["online.bank.statement.provider"]
        for order in self:
            order.fints_provider_id = Provider.search(
                [
                    ("service", "=", "fints"),
                    ("journal_id", "=", order.journal_id.id),
                    ("company_id", "=", order.company_id.id),
                ],
                limit=1,
            )

    def _fints_check_access(self):
        """Sending payments to the bank is for accounting managers only, the
        buttons are hidden, but the methods can be called via RPC"""
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(
                self.env._("Only accounting managers can send payments to the bank.")
            )

    def _fints_check(self):
        """Collect the reasons why the order cannot be sent via FinTS"""
        self.ensure_one()
        self._fints_check_access()
        errors = []
        if self.state != "generated":
            errors.append(self.env._("The payment file has to be generated first."))
        if self.payment_type != "outbound" or (
            self.payment_method_id.code != "sepa_credit_transfer"
        ):
            errors.append(
                self.env._("Only SEPA credit transfers can be sent via FinTS.")
            )
        provider = self.fints_provider_id
        if not provider:
            errors.append(
                self.env._(
                    "No FinTS provider is configured for the journal %s.",
                    self.journal_id.display_name,
                )
            )
        elif provider.fints_state != "connected":
            errors.append(
                self.env._(
                    "The FinTS provider %s is not connected to the bank.",
                    provider.name,
                )
            )
        if self.fints_state in ("confirmation", "done"):
            errors.append(self.env._("The order was already sent to the bank."))
        if any(payment.currency_id.name != "EUR" for payment in self.payment_ids):
            errors.append(self.env._("Only payments in EUR can be sent via FinTS."))
        if any(line.local_instrument == "INST" for line in self.payment_line_ids):
            # Instant transfers need their own orders (HKIPZ/HKIPM), the banks
            # reject them in a credit transfer (HKCCS/HKCCM)
            errors.append(self.env._("Instant transfers cannot be sent via FinTS yet."))
        return errors

    def _fints_payment_file(self):
        """Return the pain.001 of the order: the generated file, as attached
        when the file was generated, or a new one"""
        self.ensure_one()
        attachment = self.env["ir.attachment"].search(
            [
                ("res_model", "=", self._name),
                ("res_id", "=", self.id),
                ("mimetype", "in", ("application/xml", "text/xml")),
            ],
            order="id desc",
            limit=1,
        )
        if attachment:
            return base64.b64decode(attachment.datas)
        payment_file, __ = self.generate_payment_file()
        return payment_file

    @api.model
    def _fints_prepare_pain(self, pain):
        """Return the pain.001 with the requested execution dates set to
        "as soon as possible" (both <ReqdExctnDt>date</ReqdExctnDt> of
        pain.001.001.03 and <ReqdExctnDt><Dt>date</Dt></ReqdExctnDt> of
        pain.001.001.09)"""
        root = etree.fromstring(pain)
        ns = {"ns": root.nsmap[None]}
        for node in root.xpath("//ns:ReqdExctnDt", namespaces=ns):
            date_node = node.find("ns:Dt", namespaces=ns)
            (date_node if date_node is not None else node).text = FINTS_ASAP_DATE
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8")

    @api.model
    def _fints_pain_summary(self, pain):
        """Return the number of transactions and the control sum of a pain"""
        root = etree.fromstring(pain)
        ns = {"ns": root.nsmap[None]}
        count = int(root.xpath("string(//ns:GrpHdr/ns:NbOfTxs)", namespaces=ns))
        control_sum = Decimal(
            root.xpath("string(//ns:GrpHdr/ns:CtrlSum)", namespaces=ns) or "0"
        )
        return count, control_sum

    def action_fints_send(self):
        """Send the payment file to the bank, check the payees first"""
        self.ensure_one()
        errors = self._fints_check()
        if errors:
            raise UserError("\n".join(errors))
        if self.fints_state == "failed":
            # Sent again: the failure of the last try is over
            self.write({"fints_state": "none", "fints_message": False})
        provider = self.fints_provider_id.sudo()
        ctx = self.env.context
        ask = {
            "fints_ask_pin": not (ctx.get("fints_pin") or provider.fints_pin_set),
            "fints_ask_login": not (ctx.get("fints_login") or provider.username),
        }
        if any(ask.values()):
            # Without the stored PIN or login, they are entered for this order
            # and passed on in the context until it is sent, never stored
            Wizard = self.env["account.payment.order.fints.wizard"]
            return Wizard._fints_create_login(self, provider, ask)._action_open()
        client = provider._fints_get_client()
        # The bank may ask for a TAN when the dialog starts, e.g. once the
        # strong authentication of the access is due again
        return self._fints_run(
            provider,
            client,
            client,
            lambda: self._fints_send_steps(client, client.init_tan_response),
        )

    def _fints_send_steps(self, client, init_response=None):
        """Send the order in the open dialog, once its start is confirmed.

        :param init_response: the TAN request of the start of the dialog, if
            the bank asked for one
        :return: the result of the last step, and whether the order was sent:
            not while the start of the dialog is still to be confirmed
        """
        self.ensure_one()
        if isinstance(init_response, NeedTANResponse):
            init_response = self._fints_poll_confirmation(client, init_response)
            if isinstance(init_response, NeedTANResponse):
                return init_response, False
        provider = self.fints_provider_id.sudo()
        pain = self._fints_prepare_pain(self._fints_payment_file())
        count, control_sum = self._fints_pain_summary(pain)
        account = provider._fints_get_account(client.get_sepa_accounts())
        # The bank checks the payees first (Verification of Payee): if all
        # match, the order is executed right away and the bank asks for the
        # confirmation, otherwise the result is returned (NeedVOPResponse)
        result = client.sepa_transfer(
            account,
            pain.decode(),
            multiple=count > 1,
            control_sum=control_sum,
            pain_descriptor=PAIN_URN + self.payment_method_id.pain_version,
        )
        return self._fints_poll_confirmation(client, result), True

    def _fints_run(self, provider, client, dialog, steps):
        """Run the steps in the dialog (the client, or a resumed dialog),
        pause it if the user has to act, keep a failure on the order"""
        self.ensure_one()
        try:
            with dialog:
                result, sent = steps()
                dialog_data = None
                if isinstance(result, NeedVOPResponse | NeedTANResponse):
                    dialog_data = client.pause_dialog()
        except (FinTSClientPINError, FinTSClientTemporaryAuthError) as exc:
            # Do not try the rejected PIN again, e.g. in the scheduled pull of
            # the statements, which could lock the online access. A PIN or
            # login entered by the user is not tried again automatically.
            ctx = self.env.context
            if not (ctx.get("fints_pin") or ctx.get("fints_login")):
                provider._fints_login_rejected()
            return self._fints_failed(str(exc))
        except (FinTSClientError, FinTSSCARequiredError) as exc:
            provider._fints_store_client(client)
            return self._fints_failed(str(exc))
        provider._fints_store_client(client)
        return self._fints_next_step(provider, sent, result, dialog_data)

    @api.model
    def _fints_poll_confirmation(self, client, response):
        """Poll the decoupled confirmation within the standing dialog, until
        the bank answers or FINTS_CONFIRMATION_WAIT is over.

        A bank announcing how long to wait before the first and the following
        polls rejects an earlier one (9120 "Wartezeit vor erster Statusabfrage
        nicht eingehalten"), which would fail an order the user still can
        confirm in the app."""
        mechanism = client.get_tan_mechanisms().get(client.get_current_tan_mechanism())
        interval = (
            getattr(mechanism, "wait_before_first_poll", None)
            or FINTS_CONFIRMATION_INTERVAL
        )
        waited = 0
        while (
            isinstance(response, NeedTANResponse)
            and response.decoupled
            and waited + interval <= FINTS_CONFIRMATION_WAIT
        ):
            time.sleep(interval)
            waited += interval
            response = client.send_tan(response, "")
            interval = (
                getattr(mechanism, "wait_before_next_poll", None)
                or FINTS_CONFIRMATION_INTERVAL
            )
        return response

    def _fints_next_step(self, provider, sent, result, dialog_data):
        """Ask the user for the next step, or finish the order"""
        self.ensure_one()
        if isinstance(result, NeedVOPResponse | NeedTANResponse):
            Wizard = self.env["account.payment.order.fints.wizard"]
            wizard = Wizard._fints_create(self, provider, sent, result, dialog_data)
            if sent and isinstance(result, NeedTANResponse):
                self.fints_state = "confirmation"
            return wizard._action_open()
        return self._fints_finish(result)

    def _fints_finish(self, response):
        """Evaluate the answer of the bank to the executed order"""
        self.ensure_one()
        texts = [
            f"{resp.code} {resp.text}" for resp in getattr(response, "responses", [])
        ]
        codes = {resp.code for resp in getattr(response, "responses", [])}
        # 0010: order accepted, 0020: order executed, 0900: confirmation
        # accepted
        failed = any(code.startswith("9") for code in codes) or not (
            codes & {"0010", "0020", "0900"}
        )
        if failed:
            return self._fints_failed(
                "\n".join(texts) or self.env._("No answer of the bank.")
            )
        self.write({"fints_state": "done", "fints_message": "\n".join(texts)})
        self.message_post(
            body=self.env._("Sent to the bank via FinTS: %s", ", ".join(texts)),
        )
        self.generated2uploaded()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "message": self.env._("The payments were sent to the bank."),
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    def _fints_failed(self, message):
        """Keep the failure on the order (no exception, which would roll it
        back) and tell the user"""
        self.ensure_one()
        self.write({"fints_state": "failed", "fints_message": message})
        self.message_post(body=self.env._("Sending via FinTS failed: %s", message))
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "danger",
                "sticky": True,
                "message": self.env._("Sending via FinTS failed: %s", message),
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    def action_fints_reset(self):
        """Allow to send the order again, e.g. after closing the confirmation
        without confirming. Check in the online banking first that the
        payments were not executed."""
        self._fints_check_access()
        self.filtered(lambda o: o.fints_state in ("confirmation", "failed")).write(
            {"fints_state": "none", "fints_message": False}
        )
        return True
