# Copyright 2026 MAtthias Kuntze-Fechner (MT Software) <mkf@mt-software.de>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models
from odoo.exceptions import UserError


class OnlineBankStatementPullWizard(models.TransientModel):
    _inherit = "online.bank.statement.pull.wizard"

    def show_user_notification(self, message):
        self.ensure_one()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "warning",
                "title": self.env._("Bank Confirmation Required"),
                "message": message,
                "next": {"type": "ir.actions.act_window_close"},
                "sticky": True,
            },
        }

    def action_pull(self):
        self.ensure_one()
        provider = self._get_provider()
        try:
            action = super().action_pull()
        except UserError as error:
            if provider.service == "fints" and provider.fints_state == "tan_required":
                return self.show_user_notification(str(error))
            raise
        return action
