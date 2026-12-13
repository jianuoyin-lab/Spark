import io
import json

import pytest

from mooner.browser_profile import own_profile, profile_busy, ProfileBusyError
from mooner.spark import spark_profile_in_use, spark_worker_main


def test_shared_profile_excludes_second_owner_and_releases(tmp_path):
    with own_profile(tmp_path):
        assert profile_busy(tmp_path)
        assert spark_profile_in_use(tmp_path)
        with pytest.raises(ProfileBusyError):
            with own_profile(tmp_path):
                pytest.fail('second browser must not start')
    assert not profile_busy(tmp_path)
    with own_profile(tmp_path):
        pass


def test_spark_rejects_busy_profile(tmp_path):
    output = io.StringIO()
    with own_profile(tmp_path):
        assert spark_worker_main(tmp_path, io.StringIO('{"action":"login"}\n'), output) == 1
    assert json.loads(output.getvalue())['event'] == 'error'
