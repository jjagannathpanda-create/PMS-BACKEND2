def clean_required_text(value: object, label: str = "Value") -> str:
    """Strip and validate a required non-blank string."""
    if value is None:
        raise ValueError(f"{label} is required")
    text = str(value).strip()
    if not text:
        raise ValueError(f"{label} cannot be blank")
    return text


def clean_optional_text(value: object) -> str | None:
    """Strip an optional string, converting empty text to None."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None
