# USI semantics

USI (Uniform Software Identifier) names software, operating systems, firmware
and hardware so that an inventory item can be matched to vulnerability data.

```
usi:<type>:<namespace>:<release>:<name>[:<version>][?<qualifiers>]
```

The syntax is in `grammar.abnf`, the type table in `types.json`, the conversions
in `projections.md`, and the conformance vectors in `vectors/`.

## 1. Two levels

An identifier does one of two jobs, and the type says which.

| | Observed identifier | Product identifier |
|---|---|---|
| Type | `deb`, `rpm`, `pypi`, `appx`, … | `-` |
| Example | `usi:deb:ubuntu:26.04:curl:8.18.0-1ubuntu2.8` | `usi:-:-:-:curl:8.18.0` |
| Rule | copy the installation record, interpret nothing | named once by the USI registry |
| Computed by | any tool, with the type table and no dictionary | the registry |
| Guarantee | the same installation always yields the same string | one product release has one name |

The dictionary links the two with relations (section 8). A resolver returns the
observed identifier and, when the dictionary knows it, the product identifier.

An observed identifier names an installed package: one build. A product
identifier names a release as its publisher numbers it, whoever compiled it.

## 2. Field values

| Value | Meaning | Allowed in |
|---|---|---|
| a literal | the value | identifiers and patterns |
| `-` | not applicable: this kind of thing has no such attribute | identifiers and patterns |
| `*` | any value, or unknown | patterns only |

- An identifier without a version names the product or package itself. The
  version field is never `-`: "installed, version unknown" is the pattern `…:*`.
- Nothing that was not observed is written. An inventory that does not know a
  field emits a pattern, never a default.

## 3. Types

The type is the naming authority. It fixes what the other fields mean and how
they are normalised. `types.json` is normative and part of the format: it is
small, changes only with a release of the specification, and every
implementation embeds it. It is not the dictionary.

| Kind | Types | namespace | release | name | version |
|---|---|---|---|---|---|
| distro | `deb`, `rpm`, `apk`, `alpm` | os-release `ID` of the host | section 4 | binary package name | native version string |
| package | the Package URL types: `pypi`, `npm`, `maven`, `nuget`, `gem`, `cargo`, `golang`, `oci`, … | as in Package URL (scope, group, path), else `-` | `-` | as in Package URL | native |
| native | `appx` | `-` | `-` | package name | native |
| native | `android`, `ios`, `macos` | `-` | `-` | applicationId / bundle identifier | version shown to users |
| native | `patch` | issuing authority | product branch, or `-` | patch number | none |
| product | `-` | `-`, or a hardware model | `-`, or a hardware revision | registry slug | section 5 |

Rules that hold for every type:

- **The source is named.** "Copy the record" is not enough: `dpkg -l` prints
  `curl:amd64` where the status database says `curl`. Each entry of `types.json`
  has a `source` naming the record and the fields to read.
- **Package types mirror Package URL**: same type names, same case and
  normalisation rules (`projections.md`).
- **A type the table does not know is kept verbatim.** It comes from a later
  release of the format, or it is a private `x-…` type. Private types and names
  never appear in the public dictionary.
- `appx`: the identifier is the package name and version. The publisher id is
  the `publisher` qualifier, for the same reason as the origin of a
  distribution package: many inventories do not report it, so it cannot be part
  of what every tool computes.
- `oci`: the identity of an image is the digest of the platform-specific
  manifest. The repository and the tag are qualifiers; a tag without a digest
  is a pattern.

## 4. Distribution packages

- **Namespace**: the `ID` of `/etc/os-release`, lowercase (`rhel`, not
  `redhat`; `ol`, not `oracle`).
- **Release**: `VERSION_ID` reduced to the granularity at which the distribution
  publishes repositories and advisories: `24.04` for Ubuntu 24.04.3, `12` for
  Debian 12.8, `9` for RHEL 9.4, `3.22` for Alpine 3.22.1, `-` for a rolling
  distribution. The rule is per distribution, in `registry/namespaces/`, which
  is part of the format like the type table. For a distribution the table does
  not know, the release is `VERSION_ID` verbatim. A distribution's rule is fixed
  the day it enters the table and never changes afterwards (see section 12).
- The same rule applies whatever the identifier is computed from: an installed
  system, or a Package URL whose `distro` qualifier says `ubuntu-24.04.3`
  (release `24.04`), `redhat-8` (the Package URL vendor of `rhel`: release `8`
  of namespace `rhel`) or `jessie` (a codename the table knows: Debian `8`). A
  `distro` that names a distribution with releases but no release (`ubuntu`)
  gives the pattern `*`.
- **Name and version**: as the package manager stores them. A zero epoch is
  dropped (`0:1.2-3` is `1.2-3`); the architecture is the `arch` qualifier.
- **Origin**: a package from a third-party repository (Docker, NodeSource, a
  PPA, EPEL) keeps the same identifier. The package database does not record
  the repository, so the origin cannot be part of what every tool computes. It
  is the `origin` qualifier when the tool observes it, and an attribute of the
  dictionary entry otherwise. Version ranges of a distribution are never
  applied to a package of another origin.
- **Pockets** (security, updates, backports, ESM, EUS) do not change the
  identifier; the dictionary records them.

## 5. Product identifiers

- **Name**: a slug assigned by the registry, `[a-z0-9][a-z0-9._+-]*`. A new
  commercial name is a label on the same slug, also after a rename or an
  acquisition. Each name has a status:
  - **reviewed**: decided by a person in a registry file (`registry/products/`).
    It is immutable and never reused.
  - **provisional**: assigned by the automatic rules from the NVD dictionary or
    winget. It is usable, and most names are provisional today. It does not
    change by itself: the names ledger keeps the name each NVD pair and winget
    package received the first time, whatever the rules say later. A new pair
    may join an existing product; a pair absent from the sources one day keeps
    its name. Only a review may replace a provisional name
    (`registry/products/renamed.yaml`), or NVD when it deprecates a whole pair
    into another product. A replaced name is never reused for another product
    and becomes a redirect: an identifier written with the old name keeps
    leading to the product, under its new name, for ever.
  The search site and the static files say which status a name has.
- **Version**: the one the publisher releases or the software reports about
  itself (`1.8.0_451` for Java, not an installer build number). Each product
  has one canonical spelling; the others are aliases. Hotfix levels are part of
  the version as the system reports them (`11.1.2-h3`, `15.7(3)M5`).
- **Granularity**: when two variants may diverge (Firefox and Firefox ESR,
  editions built from different code) they get separate names. Merging two
  names later is an alias; splitting one would break stored identifiers.
- **Hardware models** are namespaces. The model slug carries the vendor
  (`fortinet_fortigate_60f`): model numbers are unique per vendor only. The
  device itself is the component `hardware` under its model, its revision the
  release: `usi:-:fortinet_fortigate_60f:-:hardware`,
  `usi:-:tp-link_archer_c7:v5:hardware`. A model never takes a plain product
  name, so a device and a program of the same vendor and name
  (`h:veeam:one`, `a:veeam:one`) never compete for one. What an inventory
  usually records is the system running on the model, written with the model
  as a qualifier: `usi:-:-:-:fortios:7.4.3?hw=fortinet_fortigate_60f` (see
  qualifiers below).
- **Software reported by technical component.** Some systems do not report a
  product but a list of technical components, and their vendor's security
  notes name the same components. The name is then the component, as the
  system writes it, in lower case; never the commercial product, which is a
  bundle whose name changes. The registry lists these vendors and components
  (`registry/products/components.yaml`). SAP is the first:

  | The system reports | Identifier |
  |---|---|
  | `SAP_BASIS` release 757, SP level 0003 | `usi:-:-:-:sap_basis:757.3` |
  | `S4CORE` release 107, SP level 0005 | `usi:-:-:-:s4core:107.5` |
  | kernel release 7.93, patch number 200, 64-bit Unicode | `usi:-:-:-:sap_kernel:7.93.200?edition=krnl64uc` |
  | kernel 7.22 EXT (a release line of its own) | `usi:-:-:-:sap_kernel:7.22ext` |
  | Web Dispatcher 7.89, patch 100 | `usi:-:-:-:sap_web_dispatcher:7.89.100` |

  The version is the release in the component's own notation (`757`, `7.93`),
  then the levels the system reports, as integers without leading zeros, each
  optional from the right: support package level then patch level for an ABAP
  component, patch number alone for the kernel and what ships with it. A
  version that stops at the release (`757`) means any level. A build variant
  of one component (`KRNL64UC`, `KRNL64NUC`) is the qualifier `edition`.
  A CPE name that carries a component inside its version field
  (`sap:netweaver_application_server_abap:sap_basis_757`) converts to the
  component (`usi:-:-:-:sap_basis:757`).
- **Firmware numbered per model**: the namespace is the hardware model slug,
  the release its hardware revision or `-`, and the name a component
  (`hardware` for the device itself, `firmware`, `bios`, `bmc`, `ec`,
  `microcode`, `bootloader`, …):
  `usi:-:tp-link_archer_c7:v5:firmware:3.15.3`.
- **Systems numbered across models** (FortiOS, Junos, Cisco IOS) are ordinary
  products; the model is the `hw` qualifier:
  `usi:-:-:-:fortios:7.4.3?hw=fortinet_fortigate_60f`.
  The test: without the hardware, do name and version still denote one thing?
  FortiOS 7.4.3 does; "BIOS 1.14.0" does not.

Software with no native installation key (a classic Windows desktop application
known by a display name, an appliance) only exists at this level and depends on
the registry. Until the registry has an entry the answer is "no identifier
yet", never a guess.

- **Components and built-in applications.** An entry that is a part of a
  product (a module, a helper, a language pack) is named with that product,
  without its own version unless the product's: the registry says which
  (`registry/products/families.yaml`). An application a system ships with and
  updates (Siri, Finder, Contacts on macOS, Safari on iOS) is a part of the
  system: `usi:-:-:-:macos:15.5` (`registry/products/builtin.yaml`).
- **Not enough to name.** A display name alone does not identify a store
  application on iOS or Android ("Chrome" on iOS is not Chrome for desktops):
  without the store identifier (bundle ID, application ID) the answer is "no
  identifier yet".

## 6. Qualifiers

Qualifiers describe an observation. They are not identity: identity is the
string before `?`, and the dictionary keys its entries on it.

They are not ignored either. An advisory may put a condition on a qualifier
("FortiOS 7.4.3 where `hw` is one of …", "only `arch=amd64`"), and a qualifier
of a pattern is a condition when matching.

Registered keys: `arch`, `lang`, `edition`, `channel`, `hw` (hardware model a
system runs on), `origin` (third-party repository), `publisher` (AppX publisher id), `tsw` (target platform),
`build`, `vcode`, `subpath`, plus the qualifiers of Package URL
(`repository_url`, `tag`, `classifier`, `type`, …). Other keys start with `x-`.

## 7. Canonical form, equality, patterns

- `usi.types.normalize` gives the canonical form: lowercase scheme, type and
  qualifier keys; case and name rules of the type; zero epoch dropped; sorted
  qualifiers; uppercase hex.
- Two identifiers are the same when their canonical identities are equal as
  strings. No other comparison is defined.
- The dictionary only holds canonical identifiers. Any other known spelling is
  an alias pointing to exactly one of them.
- A pattern matches an identifier when they are equal field by field, `*`
  matching anything. Patterns are queries; they are never stored as identity.

## 8. Relations

The dictionary publishes typed relations instead of a vendor field.

| Relation | From → to | Vulnerabilities follow it |
|---|---|---|
| `derived_from` | distribution package → product release | no (backports) |
| `packages` | vendor package built once for every distribution → product release | yes |
| `source_package` | binary packages → their source package | advisories are written per source package |
| `rebuild_of` | Rocky / Alma / Oracle package → RHEL package | no: each distribution publishes its own advisories |
| `same_package_as` | package of a derivative shipped verbatim from its base (Mint → Ubuntu) | yes |
| `build_of` | Temurin, Corretto, Zulu → OpenJDK | yes |
| `bundles` | a product embeds another | not automatically |
| `cpe` | product ↔ CPE names, marked exact / broader / narrower | through NVD |
| `alias` | another spelling → the canonical identifier | identity |

Patches. Some products change their security state without changing version
(.NET Framework stays 4.8 after a security update). The state of a machine is
therefore a set of identifiers: products, packages and patches. A patch is
`usi:patch:<authority>:<branch>:<number>` and means nothing by its presence
alone; four relations give it its effect: `applies_to` (patch → product and
versions, with the level from which the fix is built in), `supersedes` (patch
→ older patch), `requires` (patch → patch that must be applied first) and
`fixes` (patch → advisory). Two patches that must both be applied are two
`fixes` relations, not a relation between the patches.

The number is written as its authority writes it, without any prefix the
authority does not use: `usi:patch:microsoft:-:KB5044284`, and
`usi:patch:sap:-:3594142` for an SAP Security Note (decimal digits, no leading
zeros; SAP numbers its notes across all its products, so the branch is `-`).

## 9. Rules that make every choice defensible

1. The canonical version is the one the publisher releases or the software
   reports about itself.
2. Nothing that was not observed is written. Unknown is `*`, not a default.
3. Every registry entry keeps the raw strings observed, the rule applied and
   the source.
4. Ambiguity returns every candidate with the basis that produced it. Nothing
   is picked silently.

## 10. Declared limits

- **Same name and version from another origin.** A package rebuilt under the
  same version by a private repository, a private registry serving a name that
  also exists on the public one, or a sideloaded AppX package reusing the name
  of another publisher's, gets the same identifier. Only a file
  hash tells them apart; that is the job of other standards.
- **Self-compiled, statically linked or vendored copies** are not observed
  through an installation record.
- **Not modelled**: asset identity (serial numbers, hostnames), runtime state
  and configuration, signature and content database versions, and
  applicability logic. Version ranges are expressed outside the identifier,
  with each type's native ordering (`src/usi/versions/` for deb, rpm and apk).

## 11. Open points

- A locally computed type for Windows desktop software (MSI product code,
  uninstall entry) and for macOS package receipts, so that an identifier exists
  before the registry knows the product.
- Version ordering and a range syntax for product identifiers.
- Types for snap, flatpak, nix, opkg and Windows package managers, which
  Package URL does not define.
- `ios` and `macos`: bundle identifiers are lowercased; to be confirmed against
  platform behaviour.

## 12. Evolution

`usi:` is version 1 of the format, permanently. An incompatible revision must
announce itself (`usi.2:`).

Compatible changes:
- adding a type or a qualifier;
- adding a distribution to `registry/namespaces/`, for identifiers written from
  then on. Identifiers written before, with the release verbatim, stay valid:
  the dictionary records them as aliases of the canonical form;
- reviewing a provisional product name, which either confirms it or replaces it
  through `registry/products/renamed.yaml` (section 5);
- following NVD when it deprecates a whole vendor/product pair into another
  product: the old name becomes a redirect.

Never done: changing the release rule of a distribution already in the table,
reusing a product name, or changing the meaning of a reviewed name.
