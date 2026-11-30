"""Application copy is Indonesian only; English technical terms (dataset, scraping, preprocessing) stay as is.

`tr` is kept as the single place that fills `{0}` placeholders, so copy can still be passed around as templates.
"""


def tr(message, *values):
    """Format after lookup so project names and other input stay literal."""
    return message.format(*values) if values else message
