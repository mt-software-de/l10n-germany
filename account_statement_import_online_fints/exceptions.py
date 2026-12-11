# Copyright 2026 Michael Tietz (MT Software) <mtietz@mt-software.de>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import UserError


class FinTSAccessError(UserError):
    """The bank refuses the access until someone acts, e.g. confirms it or
    corrects the PIN. The state of the provider is stored before raising it,
    a manual pull shows it without rolling back"""
