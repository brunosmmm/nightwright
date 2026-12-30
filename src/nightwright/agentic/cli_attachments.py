"""`nw attachments list` (SPEC-0994): the stored pictures, metadata and decisions that agents
reported, as JSON. The reading is `attachments.listing`; this module checks the options."""
from __future__ import annotations

import json
import re

import click

from .. import completion as C

_COMMIT_RE = re.compile(r"[0-9a-fA-F]{7,40}")


@click.group("attachments")
def attachments_group():
    """Pictures, metadata and decisions agents reported (SPEC-0994).

    \b
    nw attachments list                     every record, as nw.attachment.list.v1 JSON
    nw attachments list --meta net=VBUS     those holding VBUS under the key net
    """


@attachments_group.command("list")
@click.option("--project", help="the record's project", shell_complete=C.complete_project)
@click.option("--idea", help="IDEA-N, in any case", shell_complete=C.complete_idea_id)
@click.option("--spec", help="SPEC-NNNN, in any case", shell_complete=C.complete_any_spec_id)
@click.option("--campaign", help="campaign id", shell_complete=C.complete_campaign_id)
@click.option("--run", "run_id", help="run id", shell_complete=C.complete_attachment_run)
@click.option("--commit", help="7 to 40 hex characters: a head, run or merge commit",
              shell_complete=C.complete_attachment_commit)
@click.option("--meta", multiple=True, metavar="KEY=VALUE",
              shell_complete=C.complete_attachment_meta,
              help="a value the record holds under a metadata key; repeat to require all")
@click.pass_obj
def attachments_list_cmd(cfg, project, idea, spec, campaign, run_id, commit, meta):
    """Print the stored records, oldest first, that pass every option. Read-only."""
    from . import attachments as ATT
    if commit is not None and not _COMMIT_RE.fullmatch(commit):
        raise click.BadParameter("7 to 40 hex characters", param_hint="--commit")
    pairs = []
    for text in meta:
        key, _sep, value = text.partition("=")
        if not (key and value):
            raise click.BadParameter(f"{text!r} is not KEY=VALUE", param_hint="--meta")
        pairs.append((key, value))
    records = ATT.listing(cfg, project=project, idea=idea, spec=spec, campaign=campaign,
                          run_id=run_id, commit=commit, metadata=pairs)
    click.echo(json.dumps({"schema": "nw.attachment.list.v1", "records": records}, indent=2))
