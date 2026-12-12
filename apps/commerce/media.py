from apps.catalog.media import register_resolver


def _invoice(user, oid):
    """Only the order owner (or staff with order.view) may download an invoice."""
    from .models import Invoice

    if user is None:
        return None
    inv = Invoice.objects.filter(pk=oid).select_related("order").first()
    if not inv or not inv.pdf_file:
        return None
    if inv.order.user_id == user.pk:
        return inv.pdf_file
    from apps.rbac.services import user_has_perm

    return inv.pdf_file if user_has_perm(user, "order.view") else None


register_resolver("invoice", _invoice)
