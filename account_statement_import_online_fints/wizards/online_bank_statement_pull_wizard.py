# Copyright 2026 Michael Tietz (MT Software) <mtietz@mt-software.de>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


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