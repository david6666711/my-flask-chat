"""Choose storage once per process. Never switch stores during a conversation."""
import socket
import time
from sqlalchemy.engine import make_url

TEMPORARY = 'sqlite:///render-temporary.db'


def database_for_startup(url, on_render):
    if not url:
        if on_render:
            return TEMPORARY, True
        return 'sqlite:///local_chat.db', False
    if url.startswith(('postgres://', 'postgresql://')):
        url = 'postgresql+psycopg2://' + url.split('://', 1)[1]
    parsed = make_url(url)
    if on_render and parsed.get_backend_name() == 'postgresql' and parsed.host:
        for attempt in range(2):
            try:
                socket.getaddrinfo(parsed.host, parsed.port or 5432, type=socket.SOCK_STREAM)
                break
            except socket.gaierror as err:
                if err.errno not in (socket.EAI_NONAME, socket.EAI_AGAIN):
                    raise
                if attempt:
                    return TEMPORARY, True
                time.sleep(0.5)
    return url, on_render and parsed.get_backend_name() == 'sqlite'
