"""Signed-media resolver for support-ticket attachments (customer, or staff with ticket.view)."""
from apps.catalog.media import register_resolver
from apps.rbac.services import user_has_perm


def _ticket_attachment(user, oid):
    from .models import TicketAttachment

    if user is None:
        return None
    a = TicketAttachment.objects.select_related("ticket", "reply").filter(pk=oid).first()
    if not a:
        return None
    staff = user_has_perm(user, "ticket.view")
    if staff:
        return a.file
    if a.ticket.user_id == user.pk and not (a.reply and a.reply.is_internal):
        return a.file
    return None


register_resolver("ticket_attachment", _ticket_attachment)
