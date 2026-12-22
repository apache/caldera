from typing import Any

from app.api.v2.managers.base_api_manager import BaseApiManager


class ObjectiveApiManager(BaseApiManager):
    def __init__(self, data_svc, file_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
        """A limit that is not given stays, so that nobody removes one unseen by changing the other."""
        if isinstance(data.get('limits'), dict):
            file_path = await self._get_existing_object_file_path(getattr(obj, id_property), ram_key)
            stored_limits = self.strip_yml(file_path)[0].get('limits')
            if isinstance(stored_limits, dict):
                data['limits'] = {**stored_limits, **data['limits']}
        return await super().update_on_disk_object(obj, data, ram_key, id_property, obj_class)
