from rest_framework import serializers

from .models import Payout, TeacherEarning


class EarningSerializer(serializers.ModelSerializer):
    course_title = serializers.CharField(source="course.title", read_only=True)
    payable = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = TeacherEarning
        fields = ("id", "course", "course_title", "sale_amount", "platform_percent", "platform_fee", "teacher_amount", "reversed_amount", "payable", "status",
                  "available_at", "payout", "buyer_country", "created_at")


class PayoutSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payout
        fields = ("id", "gross_amount", "tds_rate", "tds_amount", "net_amount", "status", "requested_at", "decided_at", "reject_reason", "paid_at", "payment_reference")


class PayoutDetailSerializer(PayoutSerializer):
    """Statement view: frozen breakdown with masked bank data."""
    statement = serializers.SerializerMethodField()

    class Meta(PayoutSerializer.Meta):
        fields = PayoutSerializer.Meta.fields + ("statement",)

    def get_statement(self, p):
        s = dict(p.statement or {})
        s.pop("clawbacks", None)
        return s


class AdminPayoutSerializer(PayoutDetailSerializer):
    teacher = serializers.SerializerMethodField()

    class Meta(PayoutDetailSerializer.Meta):
        fields = PayoutDetailSerializer.Meta.fields + ("teacher",)

    def get_teacher(self, p):
        return {"id": p.teacher_id, "name": p.teacher.name, "email": p.teacher.email}
