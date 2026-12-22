import os
from typing import Any

from app.api.v2.managers.base_api_manager import BaseApiManager


class ObjectiveApiManager(BaseApiManager):
    def __init__(self, data_svc, file_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
        """A limit that is not given stays, so that nobody removes one unseen by changing the other. The default objective
        has no file until somebody changes it; then the rest of it is taken from memory."""
        file_path = await self._get_existing_object_file_path(getattr(obj, id_property), ram_key)
        in_memory_only = obj.limits is not None and not os.path.exists(file_path)
        stored = self._dump_loadable_fields(obj) if in_memory_only else self.strip_yml(file_path)[0]
        if isinstance(data.get('limits'), dict) and isinstance(stored.get('limits'), dict):
            data['limits'] = {**stored['limits'], **data['limits']}
        if in_memory_only:
            return await self.replace_on_disk_object(obj, {**stored, **data}, ram_key, id_property)
        return await super().update_on_disk_object(obj, data, ram_key, id_property, obj_class)

    @staticmethod
    def _dump_loadable_fields(obj: Any) -> dict:
        return {name: value for name, value in obj.schema.dump(obj).items() if not obj.schema.fields[name].dump_only}
