# Delivery SDK package — the aggregator (``Delivery``) and per-exchange SDK
# classes are imported lazily via ``nexrade/__init__.py`` and the registry in
# ``nexrade.sdk.delivery.nexrade``, mirroring the future package. Keeping this
# file import-free avoids eagerly loading every delivery exchange module at
# ``import nexrade`` time.
