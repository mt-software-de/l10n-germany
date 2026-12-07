# Copyright 2026 MAtthias Kuntze-Fechner (MT Software) <mkf@mt-software.de>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models
from odoo.exceptions import UserError


class OnlineBankStatementPullWizard(models.TransientModel):
    _inherit = "online.bank.statement.pull.wizard"

    show_fints_connect = fields.Boolean(compute="_compute_show_fints_connect")

    def _compute_show_fints_connect(self):
        show_connect = bool(self.env.context.get("fints_show_connect"))
        for wizard in self:
            wizard.show_fints_connect = (
                show_connect and wizard._get_provider().service == "fints"
            )

    def action_fints_connect(self):
        self.ensure_one()
        return self._get_provider().action_fints_connect()

    def _action_reopen_with_connect(self, message):
        self.ensure_one()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "warning",
                "message": message,
                "next": {
                    "type": "ir.actions.act_window",
                    "name": self.env._("Online Bank Statements Pull Wizard"),
                    "res_model": self._name,
                    "res_id": self.id,
                    "view_mode": "form",
                    "target": "new",
                    "context": dict(self.env.context, fints_show_connect=True),
                },
            },
        }

    def action_pull(self):
        self.ensure_one()
        provider = self._get_provider()
        try:
            action = super().action_pull()
        except UserError as error:
            if provider.service == "fints" and provider.fints_state == "tan_required":
                return self._action_reopen_with_connect(str(error))
            raise
        return action
