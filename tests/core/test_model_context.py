"""客户端作用域隔离及原协议错误保留。"""
import inspect
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from core.model_context import ModelContext, scoped_client, use_model_context


class Client:
    def __init__(self):self.calls=[]
    def chat(self, system, user, temperature=0):
        self.calls.append((system,user,temperature));return user
    def chat_full(self, *, system, user):
        return {'text':self.chat(system,user)}


def test_original_signature_keywords_positional_and_nested_wrapper_are_preserved():
    raw=Client();first=ModelContext('A\n').bind(raw);second=ModelContext('B\n').bind(first)
    assert inspect.signature(second.chat_full)==inspect.signature(raw.chat_full)
    assert second.chat('system','user',.4)=='B\nuser'
    assert first.chat_full(system='s',user='u')['text']=='A\nu'
    assert raw.calls==[('system','B\nuser',.4),('s','A\nu',0)]
    assert scoped_client(second) is raw


def test_context_restores_on_exception_and_plain_threads_do_not_inherit():
    raw=Client();barrier=threading.Barrier(2)
    def call(label):
        with use_model_context(ModelContext(label)):
            barrier.wait(2)
            return scoped_client(raw).chat('s','u')
    with ThreadPoolExecutor(2) as pool:assert list(pool.map(call,['A:','B:']))==['A:u','B:u']
    with pytest.raises(RuntimeError):
        with use_model_context(ModelContext('A:')):
            with use_model_context(None):assert scoped_client(raw) is raw
            assert scoped_client(raw).chat('s','u')=='A:u'
            raise RuntimeError('必须恢复')
    assert scoped_client(raw).chat('s','u')=='u'


def test_legacy_one_argument_and_internal_typeerror_do_not_change_meaning():
    class Old:
        def chat(self,user):return user
    assert ModelContext('背景:').bind(Old()).chat('输入')=='背景:输入'
    class Broken:
        def chat_full(self,system,user):raise TypeError('客户端内部错误')
    with pytest.raises(TypeError,match='客户端内部错误'):
        ModelContext('背景:').bind(Broken()).chat_full('s','u')
