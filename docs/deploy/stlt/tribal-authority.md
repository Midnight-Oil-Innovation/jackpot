> **Status:** Reference — STLT deployment guide for tribal authorities.

# Tribal authority deployment

## Who this is for

Tribal authorities that operate (or are building) public-health and
genomics capacity within the Tribe's own infrastructure and want
sovereignty-respecting defaults from the platform itself, not bolted on
afterward.

Most Tribal authority deployments run **Scenario A** (self-hosted
commodity infrastructure) with **sovereignty runtime policy** applied on
top. Sovereignty is not a scenario — a scenario names infrastructure, and
a Tribal authority's infrastructure is the same commodity servers anyone
else's is. What differs is the policy posture, which is runtime
configuration applicable to any scenario (ADR-0002, ADR-0006,
`architecture.md` §22). This used to be registry letter T; ADR-0017 has
the retirement mapping.

That reframing is a statement about where the settings live, not about
how much they matter. Sovereignty-respecting defaults remain the single
most important commitment the project makes about deployment, and the
posture is treated as first-class, not an edge case.

For the project's broader sovereignty alignment commitments, see
[`governance/care-principles-and-tribal-data-sovereignty.md`](../../../governance/care-principles-and-tribal-data-sovereignty.md).

## Fit rationale

Tribal authority deployments differ from state / territorial / local
deployments in ways that matter to the platform design:

- **The serving Tribe is sovereign.** Data ownership, access control,
  and benefits-sharing decisions belong to the Tribal authority, not
  to a federal or state agency. The platform's defaults must support
  that, not subtly undermine it.
- **Trust-and-verify partnerships.** Tribes that have had data taken
  and used without consent in the past (the field has a long history
  here) are reasonably wary. The platform's commitments need to be
  evident in defaults, not buried in option flags.
- **Capacity varies.** Some Tribes (Navajo Nation, Cherokee Nation,
  larger Pacific Northwest tribes) have substantial in-house data
  and bioinformatics capacity. Smaller Tribes may rely on Tribal
  Epidemiology Centers (see `tribal-epidemiology-center.md`) or on
  contracted bioinformatics services. JACKPOT must be deployable at
  either end.
- **Federal funding patterns are different.** Tribal authorities
  access funds through IHS, through Self-Determination Act 638
  contracts, through TECPHI (for TECs), and through a different
  ELC/PHIG flow than state agencies.

JACKPOT's sovereignty-policy defaults are designed to make the platform
*usable* for a Tribal authority that has decided to take on pathogen-
genomics work, without requiring the authority to spend weeks
configuring sovereignty-protections that should have been on by
default.

## Install steps

1. **Pre-engagement.** Before any deployment work: talk to the
   project maintainers about the sovereignty-policy defaults. The
   defaults are documented (see the CARE-Principles doc) but the project
   commits to direct engagement with any Tribal authority running this
   posture, to confirm the defaults fit and to surface anything that
   should be different.

2. **Pick the infrastructure shape.** Commodity servers you own — a
   single machine or several — is Scenario A. Managed Kubernetes in a
   Tribal-owned cloud account is Scenario C. Peering with a TEC or with
   other Tribes' instances does *not* change the answer: federation is a
   runtime setting on either shape, not a scenario of its own.

3. **Provision your own infrastructure.** Tribal authority
   deployments run on infrastructure controlled by the Tribe. This
   can be on-prem, in a Tribal-owned cloud account, or in a cloud
   account contracted to a vendor that serves under the Tribe's
   data-handling rules. The reference Terraform under `deploy/`
   targets GCP; AWS and Azure equivalents are community-buildable
   and on the project backlog.

4. **Run `jackpot init`, then set the sovereignty policy
   explicitly.** Answer `[t]` to the operator-type question — that is
   what points `jackpot init` at this guide — and pick A or C at the
   deployment-target question. There is **no single flag that applies
   the whole posture yet**: each setting in the Governance section below
   is configured on its own, at install time, and the one-selection
   preset is tracked (`B-SOVEREIGNTY-POLICY-PRESET`) rather than built.
   Work the list, and do it at install rather than afterward —
   retrofitting is where flags get missed.

5. **Configure your Tribal Research Review Board (or equivalent).**
   The platform's pre-publish checklist asks for the TRRB's approval
   reference (a ticket ID, a meeting-minutes pointer, a research
   protocol number — whatever your TRRB uses). The platform does not
   try to replicate or replace the TRRB; it just makes sure the
   approval reference is captured before any external submission.

6. **Decide on federation peers.** Federation is OFF by default on
   every scenario. If you intend to peer with a TEC or with other
   Tribes, manually whitelist each peer instance after explicit
   agreement. There is no auto-discovery, under any posture.

7. **Configure deletion-on-request workflow.** This posture uses
   tombstone-and-vacuum (hard delete from operator-side storage with
   only an audit trail of the *fact* of deletion). Decide who in
   the Tribal authority can approve deletion requests; configure the
   approver list in `jackpot init`.

8. **Document operator-side benefits-sharing.** Write your
   deployment's `docs/operator-benefits-sharing.md` <!-- drift-ok: `docs/operator-benefits-sharing.md` a doc the operator writes, not one this repo ships --> describing how
   the Tribe receives benefits from data analyses (citation
   requirements, data-back arrangements, collaboration controls).

## Governance and data handling

This section is the most important in this guide.

- **Sample auto-publish to NCBI/INSDC:** OFF by default. Each export
  to a public repository is an explicit per-sample decision, with
  TRRB-approval reference recorded. There is no "publish all samples
  with sharing-level public" auto-batch under this posture.
- **Federation peering:** OFF by default. Manual whitelist only. No
  auto-discovery.
- **Sharing-level default:** PRIVATE, with sovereignty annotation
  visible at any access-request prompt.
- **Data-back from external analysis:** OFF by default. The Tribal
  authority decides per sample whether to subscribe to NCBI Pathogen
  Detection cluster updates / Pathogenwatch typing / etc.
- **Deletion-on-request:** Tombstone-and-vacuum (hard delete from
  operator-side storage). The audit log preserves the *fact* of the
  deletion (when, by whom, why) but not the deleted content. This
  is *not* the platform's default soft-delete pattern.
- **Federation-aware deletion:** When federation is enabled and a
  sample has been shared with peers, deletion at the home instance
  propagates to peers as a deletion command. Default SLA: 30 days.
  Peers that fail to honor are flagged for the Tribal authority's
  review.
- **Pre-publish checklist:** Required (not optional) for any external
  submission. Captures TRRB approval reference, citation form, and
  post-publish data-back arrangement.
- **Previously-published tag:** Samples that were exported before a
  deletion request retain a "previously published" tag past vacuum,
  so the Tribal authority can track which external destinations may
  still hold derivatives.
- **DLP gate:** ON, and not operator-disableable under this posture.
- **No model-training use:** Tribal data is never used by the project
  for training models, building reference datasets, or any other
  project-side analytics. (True for all scenarios; called out
  explicitly here.)
- **Audit log retention:** 7 years minimum. Deletion events are never
  purged from the audit log even after the underlying sample is
  vacuumed.

## Funding sources

| Source | Eligibility | Use | Fit |
|---|---|---|---|
| **IHS direct service / Self-Determination Act 638** | Tribal authorities | Healthcare and public health | ✅ Direct fit for Tribe-deployed JACKPOT |
| **TECPHI (Tribal Epi Center PH Infrastructure)** | TECs (passed through to Tribes if the TEC supports Tribal deployments) | Public health capacity, data systems | ✅ Indirect fit |
| **CDC cooperative agreements specific to Tribal Nations** | Tribal authorities | Various | ✅ Variable; some lines exist |
| **ELC (when Tribal Nation receives directly)** | Eligible Tribal authorities | Lab capacity | ✅ When applicable |
| **Tribal own funds** | Self | Anything | ✅ Variable by Tribe |
| **Foundation funding (Doris Duke, RWJF, Wellcome)** | Various | Open-source infrastructure, sovereignty research | ✅ Possible for grant-focused deployments |

## Workforce considerations

The workforce capacity question matters more for Tribal authority
deployments than for state deployments because the operator-side team
is often smaller and the project-side maintainer cannot reasonably
"escalate to the on-call rotation" the way a vendor would.

- **Bioinformatics staff:** 0.25–1 FTE depending on Tribe size and
  sequencing volume.
- **Data sovereignty / TRRB liaison:** 0.1–0.25 FTE for the
  pre-publish checklist workflow.
- **IT operations:** 0.25–0.5 FTE for a managed-cloud deployment;
  more for on-prem.
- **Project maintainer engagement:** The project commits to engaging
  directly with sovereignty-policy deployments at install time and on
  governance-relevant decisions. This is in addition to (not instead
  of) the deployment's own IT capacity.

## Common pitfalls

- **Installing first and retrofitting the sovereignty settings
  afterward.** Work the Governance list below at install time. Until
  the policy preset lands, these are individual settings, and
  retrofitting them is error-prone — easy to miss a flag.
- **Treating federation as "off" in name only.** The federation-off
  default is meaningful: if you enable peering, do
  it deliberately, document the peer approval, and make sure your
  deletion workflow propagates.
- **Underestimating the pre-publish checklist's value.** It feels
  like overhead when sequencing volumes are small. It pays off when
  an audit later asks "what authorized this submission?" and you
  have a full chain.
- **Skipping the project-side engagement at install.** The project
  maintainers commit to engaging with these installs because
  the defaults need to fit your specific Tribal authority's
  governance structure. Use that engagement.

## Pilot partnerships

The project actively seeks Tribal-authority and TEC pilot partners.
The Northwest Portland Area Indian Health Board (NPAIHB) — and through
them, member Tribes in the Pacific Northwest — is named in the
project's design documents (`docs/jackpot_cdc_dmi_stlt_overview.md
§11`) as a pilot candidate. If your Tribe is interested in piloting,
the project welcomes a conversation.

## Further reading

- `governance/care-principles-and-tribal-data-sovereignty.md` — the
  full mapping from CARE Principles to JACKPOT defaults.
- `docs/jackpot_cdc_dmi_stlt_overview.md §6` and §7 — the
  architectural reasoning behind the sovereignty-policy defaults.
- `docs/adr/0017-compose-profiles-are-infrastructure.md` — why the
  sovereignty posture is runtime policy rather than its own scenario
  letter, and what the retired letters map to.
- Carroll and others (2020). "The CARE Principles for Indigenous Data
  Governance." *Data Science Journal*, 19(1): 43.
- Native BioData Consortium — https://nativebio.org/
