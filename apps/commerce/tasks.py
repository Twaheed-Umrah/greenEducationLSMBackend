import io
import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone

from . import refunds, webhooks
from .gateway import GatewayError, GatewayNotConfigured
from .models import Invoice, Order, ReconciliationLog, Refund

logger = logging.getLogger(__name__)


@shared_task(name="apps.commerce.tasks.render_invoice_pdf", bind=True, max_retries=3, default_retry_delay=60)
def render_invoice_pdf(self, order_id):
    """Generate the invoice PDF. A rendering failure is recorded on the invoice and retried; it never affects the payment."""
    from .services import create_invoice

    order = Order.objects.select_related("user").get(pk=order_id)
    inv = Invoice.objects.filter(order=order).first() or create_invoice(order)
    if inv.pdf_file:
        return "exists"
    try:
        inv.pdf_file.save(f"{inv.number}.pdf", ContentFile(build_invoice_pdf(inv)), save=False)
        inv.pdf_error = ""
        inv.save()
        return "ok"
    except Exception as e:
        logger.exception("invoice pdf failed")
        inv.pdf_error = e.__class__.__name__
        inv.save(update_fields=["pdf_error", "updated_at"])
        raise self.retry(exc=e)


def build_invoice_pdf(inv: Invoice) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, title=f"Invoice {inv.number}")
    b = inv.billing or {}
    story = [Paragraph(settings.COMPANY_NAME, ss["Title"]),
             Paragraph(f"{settings.COMPANY_ADDRESS}" + (f" &nbsp; GSTIN: {settings.COMPANY_GSTIN}" if settings.COMPANY_GSTIN else ""), ss["Normal"]), Spacer(1, 10),
             Paragraph(f"<b>Tax Invoice {inv.number}</b>", ss["Heading2"]),
             Paragraph(f"Date: {timezone.localtime(inv.issued_at):%d %b %Y} &nbsp; Order: {inv.order.number}", ss["Normal"]),
             Paragraph(f"Billed to: {b.get('name') or b.get('customer', '')} ({b.get('email', '')})", ss["Normal"]),
             Paragraph(", ".join(x for x in [b.get("address"), b.get("city"), b.get("state"), b.get("pincode"), b.get("country")] if x), ss["Normal"])]
    if b.get("gstin"):
        story.append(Paragraph(f"Customer GSTIN: {b['gstin']}", ss["Normal"]))
    story.append(Spacer(1, 10))
    rows = [["Item", "Price", "Discount", "Tax", "Total"]] + [[l["title"][:55], l["unit_price"], l["discount"], l["tax"], l["total"]] for l in inv.lines]
    t = Table(rows, repeatRows=1, colWidths=[230, 60, 60, 60, 70])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A8A")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                           ("ALIGN", (1, 0), (-1, -1), "RIGHT")]))
    story += [t, Spacer(1, 10), Paragraph(f"Subtotal: {inv.subtotal} &nbsp; Discount: {inv.discount_total} &nbsp; Tax: {inv.tax_total} &nbsp; <b>Total paid: {inv.total}</b>", ss["Normal"])]
    tb = inv.tax_breakup or {}
    if tb:
        story.append(Paragraph("GST: " + ", ".join(f"{k.upper()} {v}" for k, v in tb.items() if k not in ("inclusive",)), ss["Normal"]))
    doc.build(story)
    return out.getvalue()


@shared_task(name="apps.commerce.tasks.generate_missing_invoices")
def generate_missing_invoices():
    """Paid+fulfilled orders without an invoice or PDF (e.g. the worker was down) are completed here."""
    n = 0
    for o in Order.objects.filter(status__in=["paid", "partially_refunded", "refunded"], fulfilled_at__isnull=False).filter(invoice__isnull=True)[:200]:
        render_invoice_pdf.delay(o.pk)
        n += 1
    for inv in Invoice.objects.filter(pdf_file="")[:200]:
        render_invoice_pdf.delay(inv.order_id)
        n += 1
    return n


@shared_task(name="apps.commerce.tasks.reconcile_pending_payments")
def reconcile_pending_payments():
    """1) pending orders: ask Razorpay what happened (covers lost webhooks / closed browser tabs); 2) expire stale ones;
    3) paid-but-unfulfilled orders get fulfilment re-attempted."""
    from .services import _fulfill_safely, expire_stale_orders, reconcile_order

    out = {"captured": 0, "errors": 0}
    cutoff = timezone.now() - timedelta(minutes=3)
    try:
        for o in Order.objects.filter(status="pending", payments__isnull=False, created_at__lt=cutoff).distinct()[:200]:
            try:
                if reconcile_order(o) == "captured":
                    out["captured"] += 1
            except GatewayError:
                out["errors"] += 1
    except GatewayNotConfigured:
        return {"skipped": "gateway_not_configured"}
    out["expired"] = expire_stale_orders()
    for o in Order.objects.filter(status__in=["paid", "partially_refunded"], fulfilled_at__isnull=True)[:100]:
        _fulfill_safely(o.pk)
    return out


@shared_task(name="apps.commerce.tasks.reconcile_refunds")
def reconcile_refunds():
    """Send approved refunds that never reached Razorpay; poll 'processing' refunds whose webhook may have been lost."""
    from .gateway import get_gateway

    sent = polled = 0
    for r in Refund.objects.filter(status="approved", razorpay_refund_id__isnull=True)[:100]:
        refunds.send_to_gateway(r.pk)
        sent += 1
    try:
        gw = get_gateway()
    except GatewayNotConfigured:
        return {"sent": sent, "skipped": "gateway_not_configured"}
    for r in Refund.objects.filter(status="processing", updated_at__lt=timezone.now() - timedelta(minutes=10))[:100]:
        try:
            remote = gw.fetch_refund(r.razorpay_refund_id)
        except GatewayError:
            continue
        polled += 1
        if remote.get("status") == "processed":
            refunds.finalise(r.pk, remote)
            ReconciliationLog.objects.create(kind="refund", reference=r.razorpay_refund_id, outcome="fixed")
        elif remote.get("status") == "failed":
            refunds.mark_refund_failed(r.pk, "gateway_reported_failure")
    return {"sent": sent, "polled": polled}


@shared_task(name="apps.commerce.tasks.retry_failed_webhooks")
def retry_failed_webhooks():
    return webhooks.retry_failed()
