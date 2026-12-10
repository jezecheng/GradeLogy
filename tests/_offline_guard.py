"""Test-only network guard; imported before application/config initialization."""
import socket


def blocked(*args, **kwargs):
    raise AssertionError("Offline tests cannot open sockets or resolve DNS; mock the transport")


def install(setattr_fn=setattr):
    """Cover import-time/background calls as well as ordinary pytest fixtures."""
    for name in ("connect", "connect_ex", "send", "sendall", "sendto", "sendmsg"):
        if hasattr(socket.socket, name):
            setattr_fn(socket.socket, name, blocked)
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        setattr_fn(socket, name, blocked)


def pytest_load_initial_conftests():
    # The runner loads this plugin explicitly, including when pytest is given
    # a generated test outside tests/ and therefore has no suite conftest.
    install()
