from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.common.exceptions import NotFound
from apps.common.permissions import require

from . import services
from .models import Permission, Role


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ("code", "resource", "description")


class RoleSerializer(serializers.ModelSerializer):
    permissions = serializers.SlugRelatedField(many=True, slug_field="code", read_only=True)
    users = serializers.SerializerMethodField()

    class Meta:
        model = Role
        fields = ("id", "code", "name", "description", "is_system", "permissions", "users")

    def get_users(self, r) -> int:
        return r.user_links.count()


class RoleWriteSerializer(serializers.Serializer):
    code = serializers.SlugField(max_length=40, required=False)
    name = serializers.CharField(max_length=80, required=False)
    description = serializers.CharField(max_length=300, required=False, allow_blank=True)
    permissions = serializers.ListField(child=serializers.CharField(max_length=60), required=False)


class RoleAssignSerializer(serializers.Serializer):
    roles = serializers.ListField(child=serializers.SlugField(max_length=40))


class PrimaryRoleSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=["super_admin", "admin", "sub_admin", "support", "teacher", "student"])


@extend_schema(tags=["admin-rbac"], responses=PermissionSerializer(many=True))
class PermissionListView(APIView):
    permission_classes = [IsAuthenticated, require("role.view")]

    def get(self, request):
        return Response(PermissionSerializer(Permission.objects.all(), many=True).data)


@extend_schema(tags=["admin-rbac"], responses=RoleSerializer(many=True), request=RoleWriteSerializer)
class RoleListCreateView(APIView):
    def get_permissions(self):
        return [IsAuthenticated(), require("role.create" if self.request.method == "POST" else "role.view")()]

    def get(self, request):
        return Response(RoleSerializer(Role.objects.prefetch_related("permissions").order_by("code"), many=True).data)

    def post(self, request):
        ser = RoleWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        if not d.get("code") or not d.get("name"):
            raise serializers.ValidationError({"code": "Required.", "name": "Required."})
        r = services.create_role(request.user, d["code"], d["name"], d.get("description", ""), d.get("permissions", []))
        return Response(RoleSerializer(r).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["admin-rbac"], responses=RoleSerializer, request=RoleWriteSerializer)
class RoleDetailView(APIView):
    def get_permissions(self):
        code = {"GET": "role.view", "PATCH": "role.update", "DELETE": "role.delete"}.get(self.request.method, "role.view")
        return [IsAuthenticated(), require(code)()]

    def _role(self, pk):
        r = Role.objects.filter(pk=pk).first()
        if not r:
            raise NotFound("Role not found.")
        return r

    def get(self, request, pk):
        return Response(RoleSerializer(self._role(pk)).data)

    def patch(self, request, pk):
        ser = RoleWriteSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        r = services.update_role(request.user, self._role(pk), name=d.get("name"), description=d.get("description"), permission_codes_=d.get("permissions"))
        return Response(RoleSerializer(r).data)

    def delete(self, request, pk):
        services.delete_role(request.user, self._role(pk))
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["admin-rbac"], request=RoleAssignSerializer, responses=OpenApiTypes.OBJECT)
class UserRolesView(APIView):
    permission_classes = [IsAuthenticated, require("role.assign")]

    def get(self, request, pk):
        user = User.objects.filter(pk=pk).first()
        if not user:
            raise NotFound("User not found.")
        roles = user.role_links.values_list("role__code", flat=True)
        return Response({"roles": sorted(roles)})

    def put(self, request, pk):
        user = User.objects.filter(pk=pk).first()
        if not user:
            raise NotFound("User not found.")
        ser = RoleAssignSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.set_user_roles(request.user, user, ser.validated_data["roles"])
        return Response({"roles": sorted(ser.validated_data["roles"])})


@extend_schema(tags=["admin-rbac"], request=PrimaryRoleSerializer, responses=OpenApiTypes.OBJECT)
class UserPrimaryRoleView(APIView):
    permission_classes = [IsAuthenticated, require("role.assign")]

    def put(self, request, pk):
        user = User.objects.filter(pk=pk).first()
        if not user:
            raise NotFound("User not found.")
        ser = PrimaryRoleSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.set_primary_role(request.user, user, ser.validated_data["role"])
        return Response({"role": ser.validated_data["role"]})
