"""Import only in a dedicated WSGI process. No listener or default route."""
from os import environ

from whatsapp_store import create_staging_application

application = create_staging_application(environ.get)
