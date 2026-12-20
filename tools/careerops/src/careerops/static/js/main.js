// Career Ops front-end entry (native ES module, no build). Order matters only for key priorities, which are
// numeric (see core/keys.js), so imports can stay alphabetical within a layer.
import "./core/keys.js";
import "./features/theme.js";
import "./features/morph.js";
import "./features/nav.js";
import "./features/prefetch.js";
import "./features/progress.js";
import "./features/optimistic.js";
import "./features/requests.js";
import "./features/live.js";
import "./features/more-sheet.js";
import "./features/overlay.js";
import "./features/cmdk.js";
import "./features/chords.js";
import "./features/disclosures.js";
import "./features/drawer.js";
import "./features/rows.js";
import "./features/stale.js";
import "./features/edit-dialog.js";
import "./features/filters.js";
import "./features/bulk.js";
import { initDateChips } from "./features/date-chips.js";
import { initCopy } from "./features/copy.js";
import { initContact } from "./features/contact.js";
import "./elements/index.js";

initDateChips(); // delegated on document: survives htmx swaps and morphs
initCopy();
initContact();
