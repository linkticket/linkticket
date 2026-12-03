from django.apps import AppConfig


class CatalogConfig(AppConfig):
    default_auto_field = "django.db.models.AutoField"
    name = "catalog"

    def ready(self):
        # 공연·회차·공지 변경 시 main 마이크로 캐시 무효화 (common/microcache.py)
        from common.microcache import connect_invalidation

        connect_invalidation()
