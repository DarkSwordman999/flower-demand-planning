"""Run the main app with a loopback ML research proxy; requires no ML packages in main env."""
import os
from .proxy_bridge import mount_proxy
def app():
    from floraplan.main import create_app
    return mount_proxy(create_app(),os.environ.get("ML_UPSTREAM","http://127.0.0.1:8011"))
