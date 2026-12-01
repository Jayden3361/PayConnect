# Mock payment provider

The small interface in `base.py` defines the provider result. The implementation in `mock_provider.py` can return success or failure without a network call. It makes the two database paths repeatable. The caller requests an outcome in this teaching app so that both paths are easy to see in Swagger.
