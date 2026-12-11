"""Desktop ownership survives transport changes, including records written before 1.8."""
LEGACY_MARKER = 'native_ipc_v1'


def is_managed(job_input):
    return job_input.get('desktop_managed', job_input.get('desktop_transport') == LEGACY_MARKER) is True


def initialize(c):
    c.execute("""CREATE VIEW IF NOT EXISTS desktop_managed_jobs AS
        SELECT id FROM jobs WHERE coalesce(json_extract(input,'$.desktop_managed'),
            json_extract(input,'$.desktop_transport')='%s',0)=1""" % LEGACY_MARKER)
