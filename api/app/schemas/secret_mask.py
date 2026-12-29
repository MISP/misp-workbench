# What stored secrets read back as. Sending it back unchanged on update keeps
# the stored secret, so an edit form can round-trip a resource without knowing
# it.
SECRET_MASK = "********"
