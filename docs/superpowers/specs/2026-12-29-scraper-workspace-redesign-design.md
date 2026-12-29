# Web Scraper workspace redesign

## Intent

Refresh the entire authenticated web scraper workspace with the clarity of Firecrawl’s playground and the operational usefulness of Apify’s run views. Make it feel like a polished developer product. The user selected Firecrawl as the closest reference and agreed with the proposed layout, typography, and interaction principles.

## Goals and boundaries

Make starting a scrape, monitoring runs, finding saved pages, scheduling, and exporting easy to understand. Apply the same visual language to sign-in and administration. Preserve all existing routes, authentication, API contracts, data handling, and available actions. Avoid decorative charts, invented metrics, and a marketing landing page. No backend changes are planned.

## Approaches

* A Firecrawl-inspired workspace uses a compact sidebar, a prominent URL entry, clear modes and a request/results flow. It makes the core task immediately discoverable. The user chose this direction.
* An Apify-inspired operations console emphasizes runs, datasets and monitoring. It is useful for repeat operators but gives the first scrape less prominence.
* A GitHub-inspired neutral interface emphasizes dense, familiar lists and restrained color. It is readable and consistent but offers less distinctive emphasis on the scrape workflow.

Use the first approach, borrowing clear status and table patterns from the others. Build an original interface without copying logos or artwork.

## Visual system

Use a light, cool off-white application background, white content surfaces, fine cool-gray borders, dark ink text and a restrained blue-violet primary accent. Use green for success, amber for warnings and red for errors, always with text labels. Keep shadows subtle and corner radii moderate. Use Inter for interface text and IBM Plex Mono for URLs, identifiers, selectors and logs. Use 14–16 px body text, approximately 28–32 px page titles, 18–20 px section headings and 12–13 px secondary labels. Use consistent spacing, visible focus rings and accessible contrast. Preserve the existing Next.js font loading approach.

## Navigation and pages

The desktop shell has a compact branded sidebar with workspace links and account controls at the bottom. Add a slim contextual header with the current page and retain the accessible mobile navigation drawer. Keep all current destinations and admin visibility rules.

Dashboard leads with a short overview and a clear New scrape action. Show the four existing totals in compact metric cards, followed by service health and recent jobs and pages. Give jobs a readable status, URL and timestamp. Show real loading, empty and error states.

New scrape leads with a prominent target URL field and clear scrape mode choices. Keep common options visible and place advanced selectors and notifications in clearly labeled expandable sections. Keep the visual selector picker and mode-specific fields available. Show live progress, results and logs in an adjacent panel on wide screens and below the form on narrow screens. Preserve validation and the existing submission behavior.

Jobs and Pages use consistent filter bars and scan-friendly lists or tables with expandable details. Preserve pagination, retry, cancellation, deletion, version history and search. Schedules use the same form and list conventions with UTC clearly labeled. Exports present download formats and S3 options distinctly. Administration and sign-in use the same typography, controls and feedback styles.

## Interaction and responsive behavior

Use clear labels for actions, native form semantics, keyboard-accessible dialogs, visible focus and status announcements where appropriate. Keep primary actions consistent and destructive actions clearly identified. On small screens collapse the sidebar, stack panels and let dense data wrap or scroll within its container. Avoid changing the meaning of status or hiding essential controls.

## Implementation discretion and verification

Reuse the current React components and global CSS where practical, introducing small shared presentation components when repetition warrants them. The builder may choose exact spacing, icons, breakpoints and component boundaries. Follow the installed Next.js documentation for layouts, CSS and fonts. Keep the existing data hooks and API behavior intact.

Run lint, TypeScript checks and a production build. Verify desktop and mobile layouts, keyboard navigation, signed-out and signed-in states, and the scrape, job, page, schedule and export flows with available data. Record any environment limitations honestly.
