import abc

from aiohttp import web


class AuthServiceInterface(abc.ABC):

    @abc.abstractmethod
    def apply(self, app, users):
        """
        Set up security on server boot
        :param app:
        :param users:
        :return: None
        """
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def logout_user(request):
        """
        Log the user out
        :param request:
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def login_user(self, request):
        """
        Kick off all scheduled jobs, as their schedule determines
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def check_permissions(self, group, request):
        """
        Check if a request is allowed based on the user permissions
        :param group:
        :param request:
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_permissions(self, request):
        raise NotImplementedError

    @abc.abstractmethod
    def get_requester(self, request: web.Request) -> tuple[str | None, str | None]:
        """
        Tell who sends a request
        :param request:
        :return: (name, type); type is 'account' or 'api_key', the name of a key is its group
        """
        raise NotImplementedError
