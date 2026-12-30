"""Click surface for the agentic workflow (SPEC-0169). The groups are created here; each child
spec fills its own submodule via `attach(group)` so parallel branches never edit the same
file: `cli_projects` (SPEC-0170), `cli_campaign` (SPEC-0171), `cli_queue` (SPEC-0173/0176); `cli_profiles` (SPEC-0238) owns its group.
`register(cli, projects_group)` is called once from `nightwright.cli`."""
import click


@click.group("queue")
def queue_group():
    """Agentic work queue (SPEC-0176): add accepted specs, tick/run the loop, park/resume.

    \b
    nw queue add SPEC-0170 --yes       queue an accepted spec (dry-run without --yes)
    nw queue list                      what is in flight, in which state, at what cost
    nw queue order                     suggested order changes (read only)
    nw queue run                       the loop (one process; lease-guarded)
    """


@click.group("campaign")
def campaign_group():
    """Campaign ledgers (SPEC-0171): show state, read the event log, append notes.

    \b
    nw campaign list                   all campaigns
    nw campaign show CAMPAIGN          state + last events
    nw campaign log CAMPAIGN           the append-only ledger
    """


def register(cli, projects_group):
    """Attach the agentic commands to the root `cli` and the existing `projects` group."""
    from . import (cli_campaign, cli_conduct, cli_conductor, cli_gate_slots, cli_hosts,
                   cli_launch, cli_ordering, cli_personas, cli_profiles, cli_projects, cli_queue,
                   cli_queue_jobs, cli_suggest, cli_summaries, cli_worker, cli_workers)

    cli_projects.attach(projects_group)
    cli_campaign.attach(campaign_group)
    cli_queue.attach(queue_group)
    cli_conduct.attach(queue_group)
    cli_conductor.attach(queue_group)
    cli_launch.attach(queue_group)
    cli_gate_slots.attach(queue_group)
    cli_queue_jobs.attach(queue_group)                  # SPEC-0512
    cli_ordering.attach(queue_group)                    # SPEC-0741
    cli_suggest.attach(queue_group)                     # SPEC-0829
    cli_summaries.attach(queue_group)                   # SPEC-0906
    cli.add_command(queue_group)
    cli.add_command(cli_worker.worker_group)            # SPEC-0336
    cli.add_command(cli_workers.workers_group)          # SPEC-0337
    cli.add_command(cli_hosts.hosts_group)              # SPEC-0529
    from .cli_gate import gate_group                    # SPEC-0381
    cli.add_command(gate_group)
    cli.add_command(cli_worker.serve_cmd)               # SPEC-0400, SPEC-0529
    cli.add_command(campaign_group)
    cli.add_command(cli_profiles.profiles_group)
    cli.add_command(cli_personas.personas_group)        # SPEC-0371
    try:  # SPEC-0183 mailbox (registered when present)
        from .cli_mailbox import mailbox_group
    except ImportError:
        mailbox_group = None
    if mailbox_group is not None:
        cli.add_command(mailbox_group)
    from .cli_escalations import escalations_group      # SPEC-0232
    cli.add_command(escalations_group)
    from .cli_herdr import herdr_group                  # SPEC-0361
    cli.add_command(herdr_group)
    from .cli_dashboard import dashboard_group          # SPEC-0401
    cli.add_command(dashboard_group)
    from .cli_data import data_group                    # SPEC-0580
    cli.add_command(data_group)
    from .cli_attachments import attachments_group      # SPEC-0994
    cli.add_command(attachments_group)
    from .cli_system import system_group                # SPEC-0880
    cli.add_command(system_group)
    from .cli_orders import order_group                 # SPEC-0701
    cli.add_command(order_group)
