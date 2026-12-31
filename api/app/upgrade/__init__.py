"""What an upgrade does to an instance's data, whatever way it is installed.

``scripts/upgrade.sh`` updates the code and the services and calls the commands
here (``python -m app.upgrade``) for the rest. To show what an upgrade would do,
it runs ``plan`` from the new version on the packages of the old one, so nothing
``plan`` imports may need a package that was only just added.
"""
