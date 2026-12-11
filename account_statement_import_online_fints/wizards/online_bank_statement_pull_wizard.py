# Copyright 2026 Michael Tietz (MT Software) <mtietz@mt-software.de>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import models

from ..exceptions import FinTSAccessError


class OnlineBankStatementPullWizard(models.TransientModel):
    _inherit = "online.bank.statement.pull.wizard"

    def action_pull(self):
        try:
            return super().action_pull()
        except FinTSAccessError as error:
            return self._fints_access_notification(error)

    def action_debug(self):
        try:
            return super().action_debug()
        except FinTSAccessError as error:
            return self._fints_access_notification(error)

    def _fints_access_notification(self, error):
        """Show the error instead of raising it, which would roll back the
        state of the provider: its client data, its connection state and the
        message to its followers"""
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "warning",
                "title": self.env._("No Access to the Bank"),
                "message": error.args[0],
                "sticky": True,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
