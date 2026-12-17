"""The live dashboard (decision 0023): a plug-in that serves the lab's pages under ``/ui``.

The pages are frames; their JavaScript reads everything from the public HTTP API and keeps it
current from ``GET /events``, so the dashboard can show nothing a script couldn't get. The
look is Floor tape (``DESIGN.md``): ``static/`` holds copies of ``design/``'s tokens, fonts,
glyphs and logo, and a test keeps them identical.
"""
