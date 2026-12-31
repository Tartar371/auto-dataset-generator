# Contributing

We welcome improvements that make the datasets easier to verify, understand,
and use. Please report a reproducible issue, propose a change, and include a
test that fails before the change and passes afterward. No contribution is
needed solely to increase counts or qualify for an external program.

## Client development
Python 3.11 or later:

    python -m pip install -e .
    python -m unittest discover -s tests -p 'test_snapshot_client.py' -v

The new tests require no network, credentials, real trading accounts, or
third-party APIs. Use a small synthetic fixture rather than committing
personal data or credentials. Preserve the existing daily-generation flow.

Useful contributions:
- Make schema validation more expressive without manufacturing missing data.
- Add a reproducible test for partial collector responses, data freshness, or
  an incompatible upstream schema.
- Improve the documentation of source attribution and reproducible research.

Please disclose relevant AI assistance, review and understand your own change,
respect upstream data rights, and follow the repository maintainer's rules.
