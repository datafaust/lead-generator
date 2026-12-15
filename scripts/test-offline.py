"""Run regression tests without socket connections or checkout credentials."""
import os
import socket
import tempfile
from pathlib import Path

import pytest


def forbidden(*args, **kwargs):
    raise AssertionError('Network connections are disabled for offline regression tests')


if __name__ == '__main__':
    # Explicit empty dotenv avoids reading a developer's credential file. Tests can
    # still monkeypatch PROJECT_ENV to exercise the loader with synthetic inputs.
    from nonprofit_leadgen import config
    for key in (*config.ENV_KEYS, 'LEAD_GENERATOR_ENV_FILE'):
        os.environ.pop(key, None)
    with tempfile.TemporaryDirectory(prefix='lead-generator-tests-') as directory:
        empty_env = Path(directory) / '.env'
        empty_env.touch()
        # Loader tests need their original constant; normal tests use an empty env.
        class OfflineEnvironment:
            @pytest.fixture(autouse=True)
            def isolated_environment(self, request, monkeypatch):
                monkeypatch.delenv('LEAD_GENERATOR_ENV_FILE', raising=False)
                if request.module.__name__ != 'test_config':
                    monkeypatch.setattr(config, 'PROJECT_ENV', empty_env)
        socket.socket.connect = forbidden
        socket.socket.connect_ex = forbidden
        socket.create_connection = forbidden
        raise SystemExit(pytest.main(['-q', '-ra'], plugins=[OfflineEnvironment()]))
