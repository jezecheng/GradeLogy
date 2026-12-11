"""Test-only network guard loaded before app/config initialization by run_tests."""
import socket


def blocked(*args, **kwargs):
    raise AssertionError("Offline tests cannot open sockets or resolve DNS; mock the transport")


def install(setattr_fn=setattr):
    """Cover import-time/background calls as well as ordinary test requests."""
    for name in ("connect", "connect_ex", "send", "sendall", "sendto", "sendmsg"):
        if hasattr(socket.socket, name):
            setattr_fn(socket.socket, name, blocked)
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        setattr_fn(socket, name, blocked)


def pytest_load_initial_conftests():
    # This standalone namespace-package plugin avoids importing tests/__init__.py,
    # which intentionally initializes the legacy test application when tests run.
    install()
