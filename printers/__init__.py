from collections.abc import Mapping

from printers import registry


class _PrinterTypesView(Mapping):
    """Backwards-compatible view over the driver registry."""

    def __getitem__(self, key):
        return registry.REGISTRY.connection_class(key)

    def __iter__(self):
        return iter(registry.REGISTRY.types())

    def __len__(self):
        return len(registry.REGISTRY.types())

    def __contains__(self, key):
        return registry.REGISTRY.has(key)

    def items(self):
        for key in registry.REGISTRY.types():
            entry = registry.REGISTRY.get(key)
            if entry is not None and entry.connection_cls is not None:
                yield key, entry.connection_cls


PRINTER_TYPES = _PrinterTypesView()


def make_printer(printer_type: str, *args, **kwargs):
    """Instantiate the right PrinterConnection subclass for `printer_type`."""
    return registry.make_printer(printer_type, *args, **kwargs)
