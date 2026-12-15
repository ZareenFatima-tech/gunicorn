#
# This file is part of gunicorn released under the MIT license.
# See the NOTICE for more information.

import datetime
import logging
import logging.handlers
import subprocess
import sys
from types import SimpleNamespace

import pytest

from gunicorn.config import Config
from gunicorn.glogging import Logger


def test_atoms_defaults():
    response = SimpleNamespace(
        status='200', response_length=1024,
        headers=(('Content-Type', 'application/json'),), sent=1024,
    )
    request = SimpleNamespace(headers=(('Accept', 'application/json'),))
    environ = {
        'REQUEST_METHOD': 'GET', 'RAW_URI': '/my/path?foo=bar',
        'PATH_INFO': '/my/path', 'QUERY_STRING': 'foo=bar',
        'SERVER_PROTOCOL': 'HTTP/1.1',
    }
    logger = Logger(Config())
    atoms = logger.atoms(response, request, environ, datetime.timedelta(seconds=1))
    assert isinstance(atoms, dict)
    assert atoms['r'] == 'GET /my/path?foo=bar HTTP/1.1'
    assert atoms['m'] == 'GET'
    assert atoms['U'] == '/my/path'
    assert atoms['q'] == 'foo=bar'
    assert atoms['H'] == 'HTTP/1.1'
    assert atoms['b'] == '1024'
    assert atoms['B'] == 1024
    assert atoms['{accept}i'] == 'application/json'
    assert atoms['{content-type}o'] == 'application/json'


def test_atoms_zero_bytes():
    response = SimpleNamespace(
        status='200', response_length=0,
        headers=(('Content-Type', 'application/json'),), sent=0,
    )
    request = SimpleNamespace(headers=(('Accept', 'application/json'),))
    environ = {
        'REQUEST_METHOD': 'GET', 'RAW_URI': '/my/path?foo=bar',
        'PATH_INFO': '/my/path', 'QUERY_STRING': 'foo=bar',
        'SERVER_PROTOCOL': 'HTTP/1.1',
    }
    logger = Logger(Config())
    atoms = logger.atoms(response, request, environ, datetime.timedelta(seconds=1))
    assert atoms['b'] == '0'
    assert atoms['B'] == 0


@pytest.mark.parametrize('auth', [
    # auth type is case in-sensitive
    'Basic YnJrMHY6',
    'basic YnJrMHY6',
    'BASIC YnJrMHY6',
])
def test_get_username_from_basic_auth_header(auth):
    request = SimpleNamespace(headers=())
    response = SimpleNamespace(
        status='200', response_length=1024, sent=1024,
        headers=(('Content-Type', 'text/plain'),),
    )
    environ = {
        'REQUEST_METHOD': 'GET', 'RAW_URI': '/my/path?foo=bar',
        'PATH_INFO': '/my/path', 'QUERY_STRING': 'foo=bar',
        'SERVER_PROTOCOL': 'HTTP/1.1',
        'HTTP_AUTHORIZATION': auth,
    }
    logger = Logger(Config())
    atoms = logger.atoms(response, request, environ, datetime.timedelta(seconds=1))
    assert atoms['u'] == 'brk0v'


def test_get_username_handles_malformed_basic_auth_header():
    """Should catch a malformed auth header"""
    request = SimpleNamespace(headers=())
    response = SimpleNamespace(
        status='200', response_length=1024, sent=1024,
        headers=(('Content-Type', 'text/plain'),),
    )
    environ = {
        'REQUEST_METHOD': 'GET', 'RAW_URI': '/my/path?foo=bar',
        'PATH_INFO': '/my/path', 'QUERY_STRING': 'foo=bar',
        'SERVER_PROTOCOL': 'HTTP/1.1',
        'HTTP_AUTHORIZATION': 'Basic ixsTtkKzIpVTncfQjbBcnoRNoDfbnaXG',
    }
    logger = Logger(Config())

    atoms = logger.atoms(response, request, environ, datetime.timedelta(seconds=1))
    assert atoms['u'] == '-'


def _logconfig(path, fmt):
    return {
        'version': 1,
        'disable_existing_loggers': False,
        'root': {'level': 'WARNING', 'handlers': ['console']},
        'formatters': {'fmt': {'format': fmt}},
        'handlers': {
            'console': {
                'class': 'logging.StreamHandler',
                'formatter': 'fmt',
                'stream': 'ext://sys.stderr',
            },
            'error_file': {
                'class': 'logging.FileHandler',
                'filename': str(path),
                'formatter': 'fmt',
            },
        },
        'loggers': {
            'gunicorn.error': {
                'handlers': ['error_file'],
                'level': 'DEBUG',
                'propagate': False,
            },
        },
    }


def test_setup_reapplies_loglevel():
    """Re-running setup picks up loglevel changes (#3353)."""
    cfg = Config()
    logger = Logger(cfg)
    assert logger.loglevel == logging.INFO

    cfg.set('loglevel', 'debug')
    logger.setup(cfg)

    assert logger.loglevel == logging.DEBUG
    assert logger.error_log.level == logging.DEBUG


def test_setup_reapplies_logconfig_dict(tmp_path):
    """Re-running setup re-reads logconfig_dict, switching handlers (#3353)."""
    cfg = Config()
    cfg.set('logconfig_dict', _logconfig(tmp_path / 'v1.log', '[V1] %(message)s'))
    logger = Logger(cfg)
    try:
        cfg.set('logconfig_dict',
                _logconfig(tmp_path / 'v2.log', '[V2] %(message)s'))
        logger.setup(cfg)

        logger.error('after reload')

        v1_log = tmp_path / 'v1.log'
        v1 = v1_log.read_text() if v1_log.exists() else ''
        assert 'after reload' not in v1
        assert '[V2] after reload' in (tmp_path / 'v2.log').read_text()
    finally:
        # don't leak the dictConfig handlers into other tests
        for handler in list(logger.error_log.handlers):
            logger.error_log.removeHandler(handler)


def test_setup_twice_does_not_stack_handlers(tmp_path):
    """Re-running setup replaces our handlers instead of stacking them."""
    cfg = Config()
    cfg.set('errorlog', str(tmp_path / 'error.log'))
    logger = Logger(cfg)

    logger.setup(cfg)

    gunicorn_handlers = [
        h for h in logger.error_log.handlers
        if getattr(h, '_gunicorn', False)
    ]
    assert len(gunicorn_handlers) == 1


def test_setup_twice_does_not_stack_syslog_handlers():
    """Re-running setup with syslog enabled must not duplicate handlers."""
    cfg = Config()
    cfg.set('syslog', True)
    cfg.set('syslog_addr', 'udp://127.0.0.1:514')
    logger = Logger(cfg)
    try:
        logger.setup(cfg)

        for log in (logger.error_log, logger.access_log):
            syslog_handlers = [
                h for h in log.handlers
                if isinstance(h, logging.handlers.SysLogHandler)
            ]
            assert len(syslog_handlers) == 1
    finally:
        # don't leak the syslog handlers into other tests
        for log in (logger.error_log, logger.access_log):
            for handler in list(log.handlers):
                log.removeHandler(handler)


_CAPTURE_CHILD = '''
import sys

from gunicorn.config import Config
from gunicorn.glogging import Logger

cfg = Config()
cfg.set('capture_output', True)
__SETUP__
logger = Logger(cfg)
print('STDOUT-MARKER', flush=True)
print('STDERR-MARKER', file=sys.stderr, flush=True)
logger.error('LOGGER-MARKER')
'''


def _run_capture_child(setup):
    script = _CAPTURE_CHILD.replace('__SETUP__', setup)
    result = subprocess.run(
        [sys.executable, '-c', script],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result


def _assert_markers_in_file(path, result):
    contents = path.read_text()
    for marker in ('STDOUT-MARKER', 'STDERR-MARKER', 'LOGGER-MARKER'):
        assert marker in contents
        assert marker not in result.stdout
        assert marker not in result.stderr


def test_capture_output_logconfig_dict_file_handler(tmp_path):
    """capture_output dup2s stdout/stderr onto a logconfig_dict file (#3209)."""
    path = tmp_path / 'capture.log'
    config = {
        'version': 1,
        'disable_existing_loggers': False,
        'formatters': {'fmt': {'format': '%(message)s'}},
        'handlers': {
            'error_file': {
                'class': 'logging.handlers.RotatingFileHandler',
                'filename': str(path),
                'formatter': 'fmt',
            },
        },
        'loggers': {
            'gunicorn.error': {
                'handlers': ['error_file'],
                'level': 'INFO',
                'propagate': False,
            },
        },
    }
    result = _run_capture_child(f"cfg.set('logconfig_dict', {config!r})")
    _assert_markers_in_file(path, result)


def test_capture_output_logconfig_file_handler(tmp_path):
    """capture_output dup2s stdout/stderr onto a logconfig ini file (#3209)."""
    path = tmp_path / 'capture.log'
    config_path = tmp_path / 'logging.ini'
    config_path.write_text(f'''
[loggers]
keys=root,gunicorn.error

[handlers]
keys=error_file

[formatters]
keys=fmt

[logger_root]
level=WARNING
handlers=

[logger_gunicorn.error]
level=INFO
handlers=error_file
qualname=gunicorn.error
propagate=0

[handler_error_file]
class=logging.handlers.RotatingFileHandler
level=INFO
formatter=fmt
args=('{path}',)

[formatter_fmt]
format=%(message)s
''')
    result = _run_capture_child(f"cfg.set('logconfig', {str(config_path)!r})")
    _assert_markers_in_file(path, result)


def test_capture_output_errorlog_file(tmp_path):
    """capture_output with an --error-log file keeps working as before."""
    path = tmp_path / 'capture.log'
    result = _run_capture_child(f"cfg.set('errorlog', {str(path)!r})")
    _assert_markers_in_file(path, result)


def test_capture_output_errorlog_dash_no_logconfig():
    """capture_output with errorlog '-' and no log config captures nothing."""
    result = _run_capture_child("cfg.set('errorlog', '-')")
    assert 'STDOUT-MARKER' in result.stdout
    assert 'STDERR-MARKER' in result.stderr
    assert 'LOGGER-MARKER' in result.stderr


def test_capture_output_logconfig_dict_console_only():
    """A console-only log config warns that output will not be captured."""
    config = {
        'version': 1,
        'disable_existing_loggers': False,
        'formatters': {'fmt': {'format': '%(message)s'}},
        'handlers': {
            'console': {
                'class': 'logging.StreamHandler',
                'stream': 'ext://sys.stderr',
                'formatter': 'fmt',
            },
        },
        'loggers': {
            'gunicorn.error': {
                'handlers': ['console'],
                'level': 'INFO',
                'propagate': False,
            },
        },
    }
    result = _run_capture_child(f"cfg.set('logconfig_dict', {config!r})")
    assert 'STDOUT-MARKER' in result.stdout
    assert 'will not be captured' in result.stderr
    assert 'LOGGER-MARKER' in result.stderr
