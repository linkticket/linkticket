"""DB 초기화: 앱 전용 최소 권한 계정 생성/갱신 → 마이그레이션.

EKS에서는 Argo CD Sync 훅 Job(helm/linkticket/templates/job-db-bootstrap.yaml)이
앱 Deployment보다 먼저 실행한다. 여러 번 실행해도 결과가 같다(멱등).

    python manage.py bootstrap_db

접속 계정(환경 변수)
  DB_USER / DB_PASSWORD           : RDS 마스터 계정 (Secrets Manager의 RDS 관리 시크릿)
                                    → 계정 생성·권한 부여·마이그레이션(DDL)에만 쓰인다
  DB_APP_USER / DB_APP_PASSWORD   : 만들 앱 계정 (Secrets Manager linkticket/dev/db-app)
  DB_APP_MAX_CONNECTIONS          : 앱 계정 동시 접속 상한 (기본 200, 계획서 6.2절)
  DB_APP_REQUIRE_SSL              : 앱 계정에 REQUIRE SSL 적용 (기본 True, 로컬 compose는 False)

앱 계정 권한은 DML(SELECT/INSERT/UPDATE/DELETE)뿐이다. 앱 파드가 침해되어도 테이블 구조 변경·삭제는 불가능하다.
RDS 관리형 마스터 비밀번호는 주기적으로 자동 교체되므로, 앱 파드는 마스터 계정을 쓰지 않는다.
"""
import os
import re

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

IDENTIFIER = re.compile(r"^[A-Za-z0-9_]{1,32}$")
APP_PRIVILEGES = "SELECT, INSERT, UPDATE, DELETE"


def env_bool(name, default):
    value = os.environ.get(name, "").strip().lower()
    return default if not value else value in ("1", "true", "yes", "on")


def build_statements(app_user, db_name, max_connections, require_ssl):
    """비밀번호는 바인딩 파라미터(%s)로 넘기고, 식별자는 정규식으로 검증한 값만 문자열에 넣는다."""
    if not IDENTIFIER.match(app_user):
        raise CommandError(f"invalid DB_APP_USER: {app_user!r}")
    if not IDENTIFIER.match(db_name):
        raise CommandError(f"invalid DB_NAME: {db_name!r}")
    # 파라미터를 넘기는 문장은 드라이버가 %-포맷을 하므로 호스트 와일드카드 %를 %%로 이스케이프한다
    account_param = f"'{app_user}'@'%%'"
    account = f"'{app_user}'@'%'"
    require = " REQUIRE SSL" if require_ssl else " REQUIRE NONE"
    return [
        (f"CREATE USER IF NOT EXISTS {account_param} IDENTIFIED BY %s", True),
        # 시크릿이 바뀐 경우까지 맞추기 위해 매번 비밀번호·TLS·접속 상한을 다시 적용한다
        (f"ALTER USER {account_param} IDENTIFIED BY %s{require} WITH MAX_USER_CONNECTIONS {int(max_connections)}",
         True),
        (f"GRANT {APP_PRIVILEGES} ON `{db_name}`.* TO {account}", False),
    ]


class Command(BaseCommand):
    help = "Create/update the least-privilege app DB account, then run migrations (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--skip-migrate", action="store_true")
        parser.add_argument("--skip-user", action="store_true")

    def handle(self, *args, **opts):
        if connection.vendor != "mysql":
            raise CommandError("bootstrap_db supports MariaDB/MySQL only")

        db_name = connection.settings_dict["NAME"]
        master_user = connection.settings_dict["USER"]

        if not opts["skip_user"]:
            app_user = os.environ.get("DB_APP_USER", "").strip()
            app_password = os.environ.get("DB_APP_PASSWORD", "")
            if not app_user or not app_password:
                raise CommandError("DB_APP_USER and DB_APP_PASSWORD are required")
            if app_user == master_user:
                raise CommandError("DB_APP_USER must differ from the master account (DB_USER)")

            statements = build_statements(
                app_user,
                db_name,
                int(os.environ.get("DB_APP_MAX_CONNECTIONS", "200")),
                env_bool("DB_APP_REQUIRE_SSL", True),
            )
            with connection.cursor() as cursor:
                for sql, needs_password in statements:
                    cursor.execute(sql, [app_password] if needs_password else None)
                cursor.execute("SHOW VARIABLES LIKE 'max_connections'")
                max_conn = cursor.fetchone()
            self.stdout.write(self.style.SUCCESS(
                f"app account '{app_user}' ready ({APP_PRIVILEGES} on {db_name}.*); "
                f"server max_connections={max_conn[1] if max_conn else '?'}"
            ))

        if not opts["skip_migrate"]:
            call_command("migrate", interactive=False, verbosity=1)
            self.stdout.write(self.style.SUCCESS("migrations applied"))
