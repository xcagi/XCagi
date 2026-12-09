"""Editable Mod source containers shared by the SDK, builders and desktop staging."""

# Keep the established search order for older sources and flat installations.
MOD_SOURCE_LAYERS = ("industry", "bridge", "employees", "tools", "foundation", "system", "custom")

if __name__ == "__main__":
    print(*MOD_SOURCE_LAYERS, sep="\n")
