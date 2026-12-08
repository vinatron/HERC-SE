"""DS8884 storage system: one console that holds the DASD of several CPCs.

model.py    the storage image: arrays, ranks, extent pools, LCUs, volumes,
            volume groups, host connections, I/O ports, users
dscli.py    DS command-line interface commands on the model
devices.py  the Hercules device server that serves the volumes
server.py   the storage console (Storage Management GUI, DSCLI, attachments)
attach.py   the Support Element's side of an attachment
"""
