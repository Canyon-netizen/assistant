"""有界背景的客户端包装；调用作用域隔离，不修改客户端或全局工厂。"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

_CURRENT = ContextVar('model_background', default=None)


class ModelContext:
    def __init__(self, text, on_call=None):
        if not isinstance(text, str) or not text:
            raise ValueError('模型背景须为非空文本')
        self.text, self.on_call = text, on_call

    def bind(self, client):
        if client is None:
            return None
        # 嵌套作用域只用当前背景，不把另一次任务的包装一并带入。
        while isinstance(client, _ContextClient):
            client = client._client
        return _ContextClient(client, self)


class _ContextClient:
    def __init__(self, client, background):
        self._client, self._background = client, background

    def __getattr__(self, name):
        value = getattr(self._client, name)
        if name not in ('chat', 'chat_full') or not callable(value):
            return value

        @wraps(value)
        def call(*args, **kwargs):
            args = list(args)
            if 'user' in kwargs:
                user = kwargs['user']
                if not isinstance(user, str):
                    raise TypeError('模型 user 内容须为文本')
                kwargs['user'] = self._background.text + user
            elif args:
                index = 1 if len(args) >= 2 else 0
                if not isinstance(args[index], str):
                    raise TypeError('模型 user 内容须为文本')
                args[index] = self._background.text + args[index]
            else:
                raise TypeError('模型调用缺少 user 内容')
            if self._background.on_call:
                self._background.on_call()
            return value(*args, **kwargs)
        return call


@contextmanager
def use_model_context(background):
    token = _CURRENT.set(background)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def scoped_client(client):
    background = _CURRENT.get()
    if background:
        return background.bind(client)
    while isinstance(client, _ContextClient):
        client = client._client
    return client
