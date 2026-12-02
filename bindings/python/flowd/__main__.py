"""``python -m flowd`` runs the ``flow`` command (the user services use it)."""

from .cli import main

raise SystemExit(main())
