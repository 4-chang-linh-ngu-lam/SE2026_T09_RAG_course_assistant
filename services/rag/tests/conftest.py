def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "integration: requires an explicitly configured external test service",
    )
