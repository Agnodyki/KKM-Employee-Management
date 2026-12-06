import os
from pathlib import Path

os.environ['KKM_SETTINGS_FILE'] = str(
    Path(__file__).with_name('test.settings.env'),
)

from .settings import *  # noqa: F403,E402

MIDDLEWARE = [
    middleware
    for middleware in MIDDLEWARE
    if middleware != 'whitenoise.middleware.WhiteNoiseMiddleware'
]
STORAGES = {
    **STORAGES,  # noqa: F405
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
    },
}
