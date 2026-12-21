# Copyright 2026 Agent ERP GmbH
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from base64 import b64decode, b64encode

from fints.client import NeedRetryResponse, NeedVOPResponse
from fints.vop import VOP_MATCH
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html_sanitize


class AccountPaymentOrderFintsWizard(models.TransientModel):
    _name = "account.payment.order.fints.wizard"
    _inherit = "online.bank.statement.fints.tan.mixin"
    _description = "Send a payment order via FinTS"

    order_id = fields.Many2one(
        comodel_name="account.payment.order", required=True, ondelete="cascade"
    )
    provider_id = fields.Many2one(
        comodel_name="online.bank.statement.provider",
        required=True,
        ondelete="cascade",
    )
    step = fields.Selection(
        selection=[
            ("login", "Login"),
            ("init", "Confirmation of the Access"),
            ("vop", "Verification of Payee"),
            ("tan", "Confirmation"),
        ],
        required=True,
        readonly=True,
    )
    # The order sent to the bank and the VOP id, besides the paused dialog and
    # the TAN request of the mixin: signed by the server as well
    # Without the stored PIN or login, they are asked for first
    fints_ask_pin = fields.Boolean(readonly=True)
    fints_ask_login = fields.Boolean(readonly=True)
    # The result of the Verification of Payee with the order, to execute it
    # despite a mismatch
    vop_data = fields.Binary(attachment=False)
    vop_result = fields.Html(readonly=True, sanitize=True)

    @api.model
    def _fints_signed_fields(self):
        return super()._fints_signed_fields() + [
            "order_id",
            "step",
            "vop_data",
        ]

    def _fints_forget_dialog(self):
        # Also the order kept for the Verification of Payee
        self.vop_data = False
        return super()._fints_forget_dialog()

    def _check_signature(self):
        self.ensure_one()
        if not self._fints_signature_valid(self.provider_id):
            raise UserError(
                self.env._(
                    "The data of the bank dialog is invalid, send the order again."
                )
            )

    @api.model
    def _fints_create(self, order, provider, sent, result, dialog_data):
        """Return the wizard of the next step: the result of the Verification
        of Payee, or the TAN request of the start of the dialog (the order is
        not sent yet) or of the order"""
        vals = {
            "order_id": order.id,
            "provider_id": provider.id,
            # The dialog includes the PIN: stored encrypted, as by the mixin
            "dialog_data": b64encode(provider._fints_encrypt(dialog_data).encode()),
        }
        if isinstance(result, NeedVOPResponse):
            vals.update(
                {
                    "step": "vop",
                    "vop_data": b64encode(result.get_data()),
                    "vop_result": self._vop_result_html(result),
                }
            )
        else:
            # The challenge with its picture or flicker code, if any
            vals.update(self._fints_tan_request_values(provider, result, dialog_data))
            vals["step"] = "tan" if sent else "init"
        vals["signature"] = self._get_signature(provider, vals)
        return self.create(vals)

    @api.model
    def _fints_create_login(self, order, provider, ask):
        """Return the wizard asking for the PIN or login, which are not
        stored"""
        return self.create(
            {"order_id": order.id, "provider_id": provider.id, "step": "login", **ask}
        )

    def action_send(self):
        """Send the order with the PIN and login entered by the user, passed
        in the context of the button"""
        self.ensure_one()
        if self.step != "login":
            raise UserError(self.env._("The order was already sent."))
        ctx = self.env.context
        if self.fints_ask_pin and not ctx.get("fints_pin"):
            raise UserError(self.env._("Enter the PIN."))
        if self.fints_ask_login and not ctx.get("fints_login"):
            raise UserError(self.env._("Enter the login."))
        return self.order_id.action_fints_send()

    def _vop_label(self, status):
        """Translated label of a result of the verification of payee"""
        labels = {
            "RCVC": self.env._("Name matches"),
            "RVMC": self.env._("Name almost matches"),
            "RVNM": self.env._("Name does not match"),
            "RVNA": self.env._("Check not possible"),
            "PDNG": self.env._("Check pending"),
        }
        return labels.get(status, status or "")

    @api.model
    def _vop_explanations(self, result):
        """Return the explanations of the bank per result code: Atruvia sends
        them for the whole order, each prefixed with its code ("RVMC Der von
        Ihnen ...")"""
        explanations = {}
        for line in result.info:
            code, __, text = line.partition(" ")
            if len(code) == 4 and code.isupper():
                explanations.setdefault(code, []).append(text)
        return {code: " ".join(texts) for code, texts in explanations.items()}

    @api.model
    def _vop_result_html(self, response):
        """Table of the payees, with the result of the bank for each"""
        result = response.result
        rows = []
        for tx in result.transactions:
            rows.append(
                Markup(
                    "<tr><td>{}</td><td>{}</td><td><b>{}</b></td><td>{}</td></tr>"
                ).format(
                    tx.name or "",
                    tx.iban or "",
                    self._vop_label(tx.result or result.result),
                    tx.info or "",
                )
            )
        html = Markup(
            "<table class='table table-sm'><thead><tr><th>{}</th><th>{}</th>"
            "<th>{}</th><th>{}</th></tr></thead><tbody>{}</tbody></table>"
        ).format(
            self.env._("Payee"),
            self.env._("IBAN"),
            self.env._("Result"),
            self.env._("Bank"),
            Markup("").join(rows),
        )
        explanations = self._vop_explanations(result)
        statuses = {tx.result for tx in result.transactions} or {result.result}
        for status in sorted(statuses - {VOP_MATCH, None}):
            explanation = explanations.get(status)
            if explanation:
                html += Markup("<p><b>{}</b>: {}</p>").format(
                    self._vop_label(status), explanation
                )
        notice = response.vop_result.manual_authorization_notice
        if notice:
            # The notice of the bank may contain formatting (GLS: the
            # liability notice with <b>, <br>, <p>): kept, anything else is
            # removed
            html += Markup("<div>{}</div>").format(html_sanitize(notice))
        return html

    def _action_open(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Send Payments via FinTS"),
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def _resume(self, step_function):
        """Resume the paused dialog and run the next step in it"""
        self.ensure_one()
        self.order_id._fints_check_access()
        self._check_signature()
        order = self.order_id
        provider = self.provider_id.sudo()
        dialog_data = provider._fints_decrypt(
            b64decode(self.dialog_data or b"").decode()
        )
        if dialog_data is None:
            # Encrypted with another key
            raise UserError(
                self.env._(
                    "The data of the bank dialog is invalid, send the order again."
                )
            )
        client = provider._fints_get_client()

        def steps():
            response = step_function(client)
            if self.step == "init":
                # The start of the dialog is confirmed: send the order
                return order._fints_send_steps(client, response)
            return order._fints_poll_confirmation(client, response), True

        action = order._fints_run(
            provider, client, client.resume_dialog(dialog_data), steps
        )
        # The paused dialog is used: a next step has a wizard of its own
        self._fints_forget_dialog()
        wizard = (
            self.browse(action["res_id"])
            if action.get("res_model") == self._name
            else self.browse()
        )
        if wizard.step == self.step and self.decoupled and wizard.decoupled:
            # Still the same confirmation, which is not done yet
            wizard.pending = True
        return action

    def action_execute(self):
        """Execute the order despite the result of the verification"""
        self.ensure_one()
        if self.step != "vop":
            raise UserError(self.env._("The order was already executed."))
        # Only data signed by the server is restored, for managers
        self.order_id._fints_check_access()
        self._check_signature()
        response = NeedRetryResponse.from_data(b64decode(self.vop_data))
        self.order_id.message_post(
            body=self.env._(
                "Executed despite the verification of payee by %s.",
                self.env.user.name,
            )
        )
        return self._resume(lambda client: client.approve_vop_response(response))

    def action_confirm(self):
        """The order was confirmed in the banking app, or with the TAN"""
        self.ensure_one()
        if self.step not in ("init", "tan"):
            raise UserError(self.env._("Execute the order first."))
        # Only data signed by the server is restored, for managers
        self.order_id._fints_check_access()
        self._check_signature()
        challenge = NeedRetryResponse.from_data(b64decode(self.tan_data))
        challenge.decoupled = self.decoupled
        return self._resume(lambda client: client.send_tan(challenge, self.tan or ""))

    def action_cancel(self):
        self.ensure_one()
        self._fints_forget_dialog()
        self.order_id.write({"fints_state": "none", "fints_message": False})
        self.order_id.message_post(
            body=self.env._("Sending via FinTS cancelled by %s.", self.env.user.name)
        )
        return {"type": "ir.actions.act_window_close"}
