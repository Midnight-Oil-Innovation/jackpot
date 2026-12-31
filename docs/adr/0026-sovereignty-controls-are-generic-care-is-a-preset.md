> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Sovereignty controls are named for what they do, and `care` is one preset

The controls that ADR-0006 lists are available to every organization, each
under its own toggle and a name that says what it does. `care` is a named
preset that bundles them for Indigenous data governance. Other presets may be
built from the same controls.

ADR-0006 already decided that sovereignty is runtime policy, and ADR-0007 that
the primitives ship for all deployments. This ADR settles naming and
packaging, which those two left open.

## Decision

1. **Controls are named neutrally.** Deletion on request, no automatic
   publication, federation restrictions, residency enforcement, revocable
   consent and owner audit visibility are owner-control policies. No control's
   name, toggle or documentation ties it to a category of operator.
2. **`care` stays a named preset.** It is the bundle recommended for
   Indigenous data governance, and the name is reserved for that use.
3. **Other presets are allowed.** A preset is a named set of the same toggles
   for another kind of operator, for example a municipal wastewater partner
   that is not authorized by its residents to share its data.

## Why the controls are generic

None of the six is specific to Indigenous governance. A municipality, a
hospital, a state agency under its own statute, and an operator under a
regional privacy law each need most of the list. Filing the controls under
one audience makes them hard to find for the others, which restricts use
without any technical restriction.

## Why `care` is not renamed

CARE covers Collective Benefit, Authority to Control, Responsibility and
Ethics. Software toggles implement part of Authority to Control and little
else. A county that enables deletion on request is not practicing CARE, and
labeling it so would be inaccurate. The commitment in ADR-0007 stands and
keeps its name.

## Consequences

**A preset contains only enforced toggles.** ADR-0017 deleted
`care_principles_enforced` and three other fields because nothing read them:
a field whose only consumer is a test that it exists is a claim that something
enforces it. The same rule binds presets. A preset may include a toggle only
when a module reads that toggle and enforces it, and no preset object is
created before its first enforced toggle exists. `B-SOVEREIGNTY-POLICY-PRESET`
carries that measurement and remains gated on `B-CARE-NO-AUTO-PUBLISH`.

**No single flag stands for the bundle.** A preset expands to individual
toggles at configuration time. Nothing branches on the preset's name.

**What exists today is limited.** By ADR-0006's measurement of 2026-09-03,
deletion on request is built, federation restrictions and audit are partial,
and the other three are not built. This ADR does not change that; it says how
the controls are named and grouped as they arrive.

**Documentation.** The controls are described once, in a place that is not
specific to any operator type. Operator guides and
`governance/care-principles-and-tribal-data-sovereignty.md` link to that
description and say which preset applies.

**Deployment naming.** No deployment configuration is named `sovereign`.
The default install has no posture name; a posture is a preset applied to it.

## Considered options

Renaming everything to a neutral term and dropping the CARE name was rejected
for the reasons above. Keeping the controls documented and named only under
Indigenous data sovereignty was rejected because it hides generally useful
controls from the operators who need them.
