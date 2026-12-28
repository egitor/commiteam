import pytest

# Without this, a failed assert in a helper of world.py shows no values.
pytest.register_assert_rewrite(f"{__name__}.world")
