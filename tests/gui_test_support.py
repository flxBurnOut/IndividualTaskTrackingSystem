"""Qt fixtures and bridges for asynchronous GUI acceptance tests."""
import copy
import os
import time
import uuid
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication
from management.schemas import BusinessError


@pytest.fixture(scope='session')
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope='session')
def app_with_fonts():
    application=QApplication.instance() or QApplication([])
    if application.platformName()=='offscreen' and os.name=='nt':
        for name in ('msyh.ttc','msyhbd.ttc'):
            path=Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'/name
            if path.is_file():QFontDatabase.addApplicationFont(str(path))
    return application


def wait(app, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError('Asynchronous UI did not reach the expected state')


class ControlledBridge:
    epoch, revision = 'synthetic-epoch', 10
    def __init__(self):
        self.queries, self.commands = [], []
    def query(self, name, callback=None, error=None, **params):
        self.queries.append({'name':name,'callback':callback,'error':error,'params':params,'delivered':False})
    def command(self, name, payload, callback=None, error=None, **options):
        self.commands.append({'name':name,'payload':copy.deepcopy(payload),'callback':callback,'error':error,'options':options})
    def take(self, name, *, first=False, **params):
        matches=[q for q in self.queries if q['name']==name and not q['delivered'] and all(q['params'].get(k)==v for k,v in params.items())]
        query=matches[0] if first else matches[-1]
        query['delivered']=True
        return query
    def deliver(self, name, result, **selection):
        query=self.take(name,**selection)
        query['callback'](copy.deepcopy(result))
        return query


class QueuedCoreBridge:
    """UI event-loop scheduling against the real business API in a synthetic root."""
    def __init__(self, core):
        self.core=core
        state=core.query('state')
        self.epoch,self.revision=state['epoch'],state['revision']
        self.pending=0
        self.commands=[]
    def _later(self, operation, callback, error):
        self.pending+=1
        def execute():
            try:
                result=operation()
                if 'epoch' in result:
                    self.epoch,self.revision=result['epoch'],result['revision']
                if callback:
                    callback(result)
            except BusinessError as exc:
                if error:
                    error({'code':exc.code,'message':exc.message,'details':exc.details})
                else:
                    raise
            finally:
                self.pending-=1
        QTimer.singleShot(0,execute)
    def query(self, name, callback=None, error=None, **params):
        self._later(lambda:self.core.query(name,**params),callback,error)
    def command(self, name, payload, callback=None, error=None, **options):
        self.commands.append((name,copy.deepcopy(payload),dict(options)))
        options.setdefault('epoch',self.epoch)
        options.setdefault('expected_revision',self.revision)
        options.setdefault('request_id',str(uuid.uuid4()))
        self._later(lambda:self.core.command(name,payload,**options),callback,error)
