var ZoteroCodexBridge;
var ZCBCommentsFilter;

const ZCB_ENDPOINT = "/codex/v1";
const ZCB_TOKEN = "__CODEX_BRIDGE_TOKEN__";
const ZCB_DATA_TYPES = ["collection", "item"];
const ZCB_LOAD_TIMEOUT_MS = 20000;
const ZCB_XPI_NAME = /^zotero-codex-bridge-[\w.-]+\.xpi$/;
const ZCB_NOTE_PREVIEW = 300;
const ZCB_COMMENTS_PREF = "extensions.zotero-codex-bridge.commentsOnly";
const ZCB_COMMENTS_BUTTON = "zcb-comments-only";
// The selected annotation stays visible so that a comment can be added to it.
const ZCB_COMMENTS_CSS = "#annotationsView .annotation:not(.selected):not(:has(.comment))"
	+ " { display: none !important; }";

function zcbLog(message) {
	Zotero.debug("Zotero Codex Bridge: " + message);
}

function install() {
	zcbLog("installed");
}

async function startup({ id, version, rootURI }) {
	zcbLog(`starting ${version}`);
	try {
		ZCBCommentsFilter = createCommentsFilter(id);
		ZCBCommentsFilter.start();
	}
	catch (error) {
		zcbLog(`comments filter failed to start: ${error}`);
	}
	let token;
	try {
		token = await loadBridgeToken();
	}
	catch {
		zcbLog("bridge disabled: expected a 64-character hexadecimal token at ~/.codex/zotero-bridge-token");
		return;
	}
	ZoteroCodexBridge = createBridge(version, id, token);
	Zotero.Server.Endpoints[ZCB_ENDPOINT] = ZoteroCodexBridge.Endpoint;
}

async function loadBridgeToken() {
	const validToken = /^[a-f0-9]{64}$/i;
	if (validToken.test(ZCB_TOKEN)) return ZCB_TOKEN;

	let home = Services.dirsvc.get("Home", Components.interfaces.nsIFile).path;
	let tokenPath = PathUtils.join(home, ".codex", "zotero-bridge-token");
	let token = (await IOUtils.readUTF8(tokenPath)).trim();
	if (!validToken.test(token)) throw new Error("Invalid bridge token");
	return token;
}

function shutdown() {
	try {
		ZCBCommentsFilter?.stop();
	}
	catch (error) {
		zcbLog(`comments filter failed to stop: ${error}`);
	}
	ZCBCommentsFilter = undefined;
	if (Zotero.Server.Endpoints[ZCB_ENDPOINT] === ZoteroCodexBridge?.Endpoint) {
		delete Zotero.Server.Endpoints[ZCB_ENDPOINT];
	}
	ZoteroCodexBridge = undefined;
	zcbLog("stopped");
}

function uninstall() {
	zcbLog("uninstalled");
}

// Reader sidebar: list only annotations that have a comment, with a toolbar toggle.
function createCommentsFilter(addonID) {
	let sheets = Components.classes["@mozilla.org/content/style-sheet-service;1"]
		.getService(Components.interfaces.nsIStyleSheetService);
	let uri = Services.io.newURI("data:text/css;charset=utf-8," + encodeURIComponent(ZCB_COMMENTS_CSS));

	function isOn() {
		return Zotero.Prefs.get(ZCB_COMMENTS_PREF, true) ?? true;
	}

	function setSheet(on) {
		let registered = sheets.sheetRegistered(uri, sheets.USER_SHEET);
		if (on && !registered) sheets.loadAndRegisterSheet(uri, sheets.USER_SHEET);
		if (!on && registered) sheets.unregisterSheet(uri, sheets.USER_SHEET);
	}

	function buttons() {
		return Zotero.Reader._readers.flatMap((reader) => {
			try {
				return [...reader._iframeWindow.document.querySelectorAll(`.${ZCB_COMMENTS_BUTTON}`)];
			}
			catch {
				return []; // reader still loading or already closed
			}
		});
	}

	function paint(button) {
		let on = isOn();
		button.classList.toggle("active", on);
		button.setAttribute("aria-pressed", String(on));
		button.title = on
			? "Sidebar shows only annotations with comments (click to show all)"
			: "Sidebar shows all annotations (click to show only those with comments)";
	}

	function toggle() {
		Zotero.Prefs.set(ZCB_COMMENTS_PREF, !isOn(), true);
		setSheet(isOn());
		buttons().forEach(paint);
	}

	function renderToolbar({ doc, append }) {
		let button = doc.createElement("button");
		button.className = `toolbar-button ${ZCB_COMMENTS_BUTTON}`;
		button.tabIndex = -1;
		let svgNS = "http://www.w3.org/2000/svg";
		let svg = doc.createElementNS(svgNS, "svg");
		for (let [name, value] of Object.entries({
			width: 20, height: 20, viewBox: "0 0 20 20", fill: "none", stroke: "currentColor"
		})) svg.setAttribute(name, value);
		let path = doc.createElementNS(svgNS, "path");
		path.setAttribute("d", "M3.5 4.5h13v9h-7l-3 3v-3h-3zM6.5 7.5h7M6.5 10.5h5");
		svg.append(path);
		button.append(svg);
		paint(button);
		button.addEventListener("click", toggle);
		append(button);
	}

	return {
		start() {
			setSheet(isOn());
			Zotero.Reader.registerEventListener("renderToolbar", renderToolbar, addonID);
		},
		stop() {
			Zotero.Reader.unregisterEventListener("renderToolbar", renderToolbar);
			setSheet(false);
			buttons().forEach(button => button.remove());
		}
	};
}

function createBridge(version, addonID, bridgeToken) {
	function jsonResponse(status, body) {
		return [status, "application/json", JSON.stringify(body)];
	}

	function errorResponse(status, code, message, details) {
		return jsonResponse(status, {
			ok: false,
			error: { code, message, ...(details ? { details } : {}) }
		});
	}

	function requireObject(value, name) {
		if (!value || typeof value !== "object" || Array.isArray(value)) {
			throw new Error(`${name} must be an object`);
		}
		return value;
	}

	function getLibraryID(value) {
		if (value === undefined || value === null || value === "") {
			return Zotero.Libraries.userLibraryID;
		}
		let libraryID = Number(value);
		if (!Number.isInteger(libraryID) || !Zotero.Libraries.get(libraryID)) {
			throw new Error(`Unknown libraryID '${value}'`);
		}
		return libraryID;
	}

	async function getItem(ref, { allowSelected = true } = {}) {
		ref = ref || {};
		if (ref.id !== undefined) {
			let item = await Zotero.Items.getAsync(Number(ref.id));
			if (!item) throw new Error(`Item id '${ref.id}' not found`);
			return item;
		}
		if (ref.key) {
			let item = await Zotero.Items.getByLibraryAndKeyAsync(getLibraryID(ref.libraryID), ref.key);
			if (!item) throw new Error(`Item key '${ref.key}' not found`);
			return item;
		}
		if (allowSelected) {
			let selected = Zotero.getActiveZoteroPane()?.getSelectedItems() || [];
			if (selected.length !== 1) {
				throw new Error(`Expected exactly one selected item; found ${selected.length}`);
			}
			return selected[0];
		}
		throw new Error("Item reference requires key or id");
	}

	async function getItems(refs, { defaultSelected = true } = {}) {
		if (!refs || !refs.length) {
			if (!defaultSelected) return [];
			return Zotero.getActiveZoteroPane()?.getSelectedItems() || [];
		}
		let items = [];
		for (let ref of refs) items.push(await getItem(ref, { allowSelected: false }));
		return items;
	}

	// Output is read by agents, so every response leaves out what they do not
	// use: internal ids, versions, empty values, and the user library's ID.
	function compact(object) {
		return Object.fromEntries(Object.entries(object).filter(
			([, value]) => value !== undefined && value !== null && value !== "" && value !== 0 && value !== false
		));
	}

	function otherLibrary(libraryID) {
		return libraryID === Zotero.Libraries.userLibraryID ? undefined : libraryID;
	}

	// The full record: Zotero's item JSON without the version or empty lists.
	function itemJSON(item, { children = false, fullChildren = false } = {}) {
		let data = item.toJSON();
		delete data.version;
		delete data.deleted;
		for (let name of ["tags", "collections"]) {
			if (Array.isArray(data[name]) && !data[name].length) delete data[name];
		}
		if (data.relations && !Object.keys(data.relations).length) delete data.relations;
		let result = { key: item.key, itemType: item.itemType, ...data };
		let libraryID = otherLibrary(item.libraryID);
		if (libraryID !== undefined) result.libraryID = libraryID;
		if (item.deleted) result.deleted = true;
		if (children) {
			result.children = childItems(item).map(child => fullChildren ? itemJSON(child) : childSummary(child));
		}
		return result;
	}

	function childItems(item) {
		if (!item.isRegularItem()) return [];
		return item.getAttachments().concat(item.getNotes())
			.map(id => Zotero.Items.get(id))
			.filter(Boolean);
	}

	function noteText(html) {
		return String(html || "")
			.replace(/<(br|\/p|\/h\d|\/li|\/div)[^>]*>/gi, "\n")
			.replace(/<[^>]+>/g, "")
			.replace(/&nbsp;/g, " ").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
			.replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&")
			.replace(/[ \t]+/g, " ").replace(/\s*\n\s*/g, "\n").trim();
	}

	// Attachments without access dates or charsets; notes as a plain-text preview.
	function childSummary(child) {
		let data = child.toJSON();
		let result = { key: child.key, itemType: child.itemType };
		if (child.itemType === "note") {
			let text = noteText(data.note);
			result.note = text.length > ZCB_NOTE_PREVIEW ? text.slice(0, ZCB_NOTE_PREVIEW) + "…" : text;
			if (text.length > ZCB_NOTE_PREVIEW) result.noteLength = text.length;
		}
		else {
			Object.assign(result, compact({
				title: data.title, contentType: data.contentType, linkMode: data.linkMode,
				filename: data.filename, url: data.url
			}));
		}
		if (child.deleted) result.deleted = true;
		return result;
	}

	function creatorNames(item) {
		let names = item.getCreators().map(creator => creator.lastName || creator.firstName).filter(Boolean);
		return names.length > 3 ? names.slice(0, 3).join(", ") + " et al." : names.join(", ");
	}

	// One line per item: enough to recognize and choose it, not to edit it.
	function itemSummary(item) {
		let regular = item.isRegularItem();
		return compact({
			key: item.key,
			itemType: item.itemType,
			title: regular ? item.getField("title") : item.getDisplayTitle(),
			creators: regular ? creatorNames(item) : undefined,
			date: regular ? item.getField("date") : undefined,
			DOI: regular ? item.getField("DOI") : undefined,
			parentKey: item.parentKey,
			attachments: regular ? item.numAttachments() : undefined,
			notes: regular ? item.numNotes() : undefined,
			libraryID: otherLibrary(item.libraryID),
			deleted: !!item.deleted
		});
	}

	function renderItem(item, input) {
		return input.full ? itemJSON(item) : itemSummary(item);
	}

	function topLevelItem(item) {
		while (item.parentItem) item = item.parentItem;
		return item;
	}

	// Maps notes, attachments, and annotations to the item they belong to.
	function topLevelItems(items) {
		let seen = new Map();
		for (let item of items) {
			let top = topLevelItem(item);
			if (!seen.has(top.id)) seen.set(top.id, top);
		}
		return [...seen.values()];
	}

	function diffJSON(before, after) {
		let changes = {};
		for (let field of new Set([...Object.keys(before), ...Object.keys(after)])) {
			if (field === "dateModified") continue;
			if (JSON.stringify(before[field]) !== JSON.stringify(after[field])) {
				changes[field] = [before[field] ?? null, after[field] ?? null];
			}
		}
		return changes;
	}

	function updateResult(item, before, full) {
		let after = itemJSON(item);
		return full ? { before, after } : { key: item.key, changed: diffJSON(before, after) };
	}

	function collectionJSON(collection) {
		return compact({
			key: collection.key,
			name: collection.name,
			parentKey: collection.parentKey,
			libraryID: otherLibrary(collection.libraryID),
			deleted: !!collection.deleted
		});
	}

	// An indented "KEY Name" outline, about a sixth of the size of the JSON list.
	// With `match`, one "KEY Parent/Child" line per collection whose name matches;
	// with `depth`, deeper levels are cut and counted as "[+N]".
	function collectionTree(collections, { under, match, depth } = {}) {
		let byKey = new Map(collections.map(collection => [collection.key, collection]));
		let children = new Map();
		for (let collection of collections) {
			let parent = byKey.has(collection.parentKey) ? collection.parentKey : null;
			if (!children.has(parent)) children.set(parent, []);
			children.get(parent).push(collection);
		}
		for (let list of children.values()) list.sort((a, b) => a.name.localeCompare(b.name));
		let descendants = key => (children.get(key) || []).reduce((sum, child) => sum + 1 + descendants(child.key), 0);

		if (match) {
			let needle = String(match).toLowerCase();
			let path = collection => {
				let names = [];
				for (let current = collection; current; current = byKey.get(current.parentKey)) names.unshift(current.name);
				return names.join("/");
			};
			return collections
				.filter(collection => collection.name.toLowerCase().includes(needle))
				.map(collection => `${collection.key} ${path(collection)}`)
				.sort((a, b) => a.slice(9).localeCompare(b.slice(9)))
				.join("\n");
		}

		if (under && !byKey.has(under)) throw new Error(`Collection key '${under}' not found`);
		let maxDepth = Number(depth) > 0 ? Number(depth) : Infinity;
		let lines = [];
		let walk = (key, level) => {
			for (let collection of children.get(key) || []) {
				let hidden = level + 1 >= maxDepth ? descendants(collection.key) : 0;
				lines.push(`${"  ".repeat(level)}${collection.key} ${collection.name}${hidden ? ` [+${hidden}]` : ""}`);
				if (!hidden) walk(collection.key, level + 1);
			}
		};
		walk(under || null, 0);
		return lines.join("\n");
	}

	function normalizeDOI(value) {
		return String(value).trim().replace(/^(https?:\/\/(dx\.)?doi\.org\/|doi:\s*)/i, "").toLowerCase();
	}

	function normalizeTitle(value) {
		return (String(value).toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "")
			.match(/[\p{L}\p{N}]+/gu) || []).join(" ");
	}

	function wordOverlap(a, b) {
		let left = new Set(a.split(" ")), right = new Set(b.split(" "));
		let shared = [...left].filter(word => right.has(word)).length;
		return shared / Math.max(left.size, right.size, 1);
	}

	// Item IDs in a library whose value for one of `fields` matches a LIKE pattern
	// on its lowercased value with hyphens and spaces optionally removed.
	async function itemIDsByField(libraryID, fields, pattern, { stripSeparators = false } = {}) {
		let fieldIDs = fields.map(field => Zotero.ItemFields.getID(field)).filter(Boolean);
		if (!fieldIDs.length) return [];
		let value = stripSeparators ? "REPLACE(REPLACE(LOWER(value), '-', ''), ' ', '')" : "LOWER(value)";
		return Zotero.DB.columnQueryAsync(
			`SELECT DISTINCT itemID FROM items JOIN itemData USING (itemID) JOIN itemDataValues USING (valueID)
			WHERE libraryID=? AND fieldID IN (${fieldIDs.map(() => "?").join(",")}) AND ${value} LIKE ?
			AND itemID NOT IN (SELECT itemID FROM deletedItems)`,
			[libraryID, ...fieldIDs, pattern]
		);
	}

	// Looks an item up by DOI, ISBN, and/or title in one call, before an import.
	// Each match names how it matched: "doi" (the DOI field), "doi-mention" (in
	// Extra or URL), "isbn", "title" (same words), or "title-similar".
	async function findItems(input) {
		let libraryID = getLibraryID(input.libraryID);
		if (!input.doi && !input.isbn && !input.title) throw new Error("items.find requires doi, isbn, or title");
		let matches = new Map();
		let add = (item, how) => {
			let entry = matches.get(item.id) || { item, match: [] };
			if (!entry.match.includes(how)) entry.match.push(how);
			matches.set(item.id, entry);
		};
		let load = async ids => topLevelItems(await Zotero.Items.getAsync(ids)).filter(item => !item.deleted);

		if (input.doi) {
			let doi = normalizeDOI(input.doi);
			for (let item of await load(await itemIDsByField(libraryID, ["DOI", "extra", "url"], `%${doi}%`))) {
				add(item, normalizeDOI(item.getField("DOI")) === doi ? "doi" : "doi-mention");
			}
		}
		if (input.isbn) {
			let isbn = String(input.isbn).replace(/[^\dXx]/g, "").toLowerCase();
			if (isbn.length < 10) throw new Error(`Invalid ISBN '${input.isbn}'`);
			for (let item of await load(await itemIDsByField(libraryID, ["ISBN"], `%${isbn}%`, { stripSeparators: true }))) {
				add(item, "isbn");
			}
		}
		if (input.title) {
			let wanted = normalizeTitle(input.title);
			let words = wanted.split(" ").filter(word => word.length > 2).sort((a, b) => b.length - a.length).slice(0, 4);
			if (!words.length) words = wanted.split(" ").filter(Boolean).slice(0, 1);
			if (words.length) {
				let search = new Zotero.Search();
				search.libraryID = libraryID;
				for (let word of words) search.addCondition("title", "contains", word);
				for (let item of await load(await search.search())) {
					if (!item.isRegularItem()) continue;
					let title = normalizeTitle(item.getField("title"));
					if (title === wanted) add(item, "title");
					else if (wordOverlap(title, wanted) >= 0.6) add(item, "title-similar");
				}
			}
		}
		let rank = entry => entry.match.some(how => ["doi", "isbn", "title"].includes(how)) ? 0 : 1;
		return [...matches.values()]
			.sort((a, b) => rank(a) - rank(b) || b.match.length - a.match.length)
			.slice(0, 20)
			.map(entry => ({ ...(input.full ? itemJSON(entry.item) : itemSummary(entry.item)), match: entry.match }));
	}

	function getCollection(ref, libraryID) {
		if (!ref) throw new Error("Collection reference required");
		if (typeof ref === "string") ref = { key: ref };
		if (ref.id !== undefined) {
			let collection = Zotero.Collections.get(Number(ref.id));
			if (!collection) throw new Error(`Collection id '${ref.id}' not found`);
			return collection;
		}
		let collection = Zotero.Collections.getByLibraryAndKey(
			getLibraryID(ref.libraryID ?? libraryID), ref.key
		);
		if (!collection) throw new Error(`Collection key '${ref.key}' not found`);
		return collection;
	}

	// Checks everything that can be checked without mutating the item, so a
	// batch can fail before any item is saved.
	function validatePatch(item, patch) {
		requireObject(patch, "patch");
		if (patch.itemType !== undefined && !Zotero.ItemTypes.getID(patch.itemType)) {
			throw new Error(`Unknown itemType '${patch.itemType}'`);
		}
		if (patch.fields !== undefined) {
			requireObject(patch.fields, "patch.fields");
			for (let field of Object.keys(patch.fields)) {
				if (!Zotero.ItemFields.getID(field)) throw new Error(`Unknown item field '${field}'`);
			}
		}
		for (let name of ["tagsAdd", "tagsRemove", "collectionsAdd", "collectionsRemove"]) {
			if (patch[name] !== undefined && !Array.isArray(patch[name])) {
				throw new Error(`patch.${name} must be an array`);
			}
		}
		for (let ref of (patch.collectionsAdd || []).concat(patch.collectionsRemove || [])) {
			getCollection(ref, item.libraryID);
		}
	}

	async function applyPatch(item, patch) {
		validatePatch(item, patch);
		try {
			setPatch(item, patch);
			await item.saveTx();
		}
		catch (error) {
			// Drop unsaved in-memory changes so the cached item matches the database.
			if (item.id) {
				try {
					await item.reload(null, true);
				}
				catch (reloadError) {
					Zotero.logError(reloadError);
				}
			}
			throw error;
		}
	}

	function setPatch(item, patch) {
		if (patch.itemType !== undefined) {
			let typeID = Zotero.ItemTypes.getID(patch.itemType);
			if (!typeID) throw new Error(`Unknown itemType '${patch.itemType}'`);
			item.setType(typeID);
		}

		if (patch.fields !== undefined) {
			requireObject(patch.fields, "patch.fields");
			for (let [field, value] of Object.entries(patch.fields)) {
				if (!Zotero.ItemFields.getID(field)) throw new Error(`Unknown item field '${field}'`);
				item.setField(field, value === null ? false : value);
			}
		}

		if (patch.creators !== undefined) item.setCreators(patch.creators);
		if (patch.tags !== undefined) item.setTags(patch.tags);
		if (patch.collections !== undefined) item.setCollections(patch.collections);
		if (patch.relations !== undefined) item.setRelations(patch.relations);
		if (patch.parentKey !== undefined) item.parentKey = patch.parentKey || false;
		if (patch.inPublications !== undefined) item.inPublications = !!patch.inPublications;
		if (patch.deleted !== undefined) item.deleted = !!patch.deleted;

		if (patch.tagsAdd || patch.tagsRemove) {
			let tags = item.getTags().map(tag => ({ tag: tag.tag, type: tag.type || 0 }));
			let remove = new Set((patch.tagsRemove || []).map(tag => typeof tag === "string" ? tag : tag.tag));
			tags = tags.filter(tag => !remove.has(tag.tag));
			let existing = new Set(tags.map(tag => tag.tag));
			for (let tag of patch.tagsAdd || []) {
				tag = typeof tag === "string" ? { tag, type: 0 } : tag;
				if (!existing.has(tag.tag)) tags.push(tag);
			}
			item.setTags(tags);
		}

		if (patch.collectionsAdd || patch.collectionsRemove) {
			let collections = new Set(item.getCollections());
			for (let ref of patch.collectionsAdd || []) collections.add(getCollection(ref, item.libraryID).id);
			for (let ref of patch.collectionsRemove || []) collections.delete(getCollection(ref, item.libraryID).id);
			item.setCollections([...collections]);
		}
	}

	function dataLoaded() {
		return Zotero.Libraries.getAll().every(
			library => ZCB_DATA_TYPES.every(type => library.getDataLoaded(type))
		);
	}

	// Right after startup Zotero is still loading item data, and reading an item
	// then fails with errors like "'relations' not loaded". Zotero's own local API
	// waits the same way before serving requests.
	async function waitForData() {
		let load = (async () => {
			for (let library of Zotero.Libraries.getAll()) {
				for (let type of ZCB_DATA_TYPES) {
					if (!library.getDataLoaded(type)) await library.waitForDataLoad(type);
				}
			}
		})();
		let timeout = Zotero.Promise.delay(ZCB_LOAD_TIMEOUT_MS).then(() => false);
		return Promise.race([load.then(() => true), timeout]);
	}

	async function actionStatus() {
		return {
			bridgeVersion: version,
			ready: dataLoaded(),
			zoteroVersion: Zotero.version,
			userLibraryID: Zotero.Libraries.userLibraryID
		};
	}

	function attachmentSpec(value) {
		let spec = requireObject(value, "attachment");
		let sources = ["path", "url"].filter(field => spec[field]);
		if (sources.length !== 1) {
			throw new Error("Each attachment requires exactly one of 'path' or 'url'");
		}
		if (spec.contentType && !Zotero.Attachments.FIND_AVAILABLE_FILE_TYPES.includes(spec.contentType)) {
			throw new Error(`Unsupported attachment content type '${spec.contentType}'`);
		}
		if (spec.url && !/^https?:\/\/[^\s]+$/.test(spec.url)) {
			throw new Error(`Invalid attachment URL '${spec.url}'`);
		}
		return spec;
	}

	function attachmentSpecs(value, library) {
		let attachments = value || [];
		if (!Array.isArray(attachments)) throw new Error("attachments must be an array");
		if (attachments.length > 10) throw new Error("At most 10 attachments are allowed per request");
		attachments = attachments.map(attachmentSpec);
		if (attachments.length && !library.filesEditable) {
			throw new Error(`Files cannot be added to library '${library.name}'`);
		}
		return attachments;
	}

	async function importAttachment(parent, spec) {
		let options = {
			libraryID: parent.libraryID,
			parentItemID: parent.id,
			title: spec.title,
			contentType: spec.contentType,
			fileBaseName: spec.fileBaseName
		};
		if (spec.path) {
			let file;
			try {
				file = Zotero.File.pathToFile(spec.path);
			}
			catch (error) {
				throw new Error(`Attachment path must be absolute: ${spec.path}`);
			}
			if (!file.exists()) {
				throw new Error(`Attachment file not found: ${spec.path}`);
			}
			let detectedType = await Zotero.MIME.getMIMETypeFromFile(file);
			if (!Zotero.Attachments.FIND_AVAILABLE_FILE_TYPES.includes(detectedType)) {
				throw new Error(`Attachment file is '${detectedType}', not a supported PDF or EPUB`);
			}
			if (spec.contentType && spec.contentType !== detectedType) {
				throw new Error(
					`Attachment content type mismatch: expected '${spec.contentType}', detected '${detectedType}'`
				);
			}
			options.contentType = detectedType;
			return Zotero.Attachments.importFromFile({ ...options, file: spec.path });
		}
		return Zotero.Attachments.importFromURL({
			...options,
			url: spec.url,
			referrer: spec.referrer,
			renameIfAllowedType: spec.renameIfAllowedType !== false
		});
	}

	// Selects items in the main window, switching collection or library if they
	// are not visible in the current view, as "Show in Library" does.
	async function selectItems(input) {
		let pane = Zotero.getActiveZoteroPane();
		if (!pane) throw new Error("No Zotero window is open");
		if (!input.items?.length && !input.item) throw new Error("items.select requires item or items");
		let items = input.items?.length ? await getItems(input.items) : [await getItem(input.item, { allowSelected: false })];
		if (items.length > 100) throw new Error("At most 100 items can be selected per request");
		if (new Set(items.map(item => item.libraryID)).size > 1) {
			throw new Error("Items from different libraries cannot be selected together");
		}
		await pane.selectItems(items.map(item => item.id), { inLibraryRoot: !!input.inLibraryRoot });
		Zotero.getMainWindow()?.focus();
		let selected = new Set(pane.getSelectedItems().map(item => item.id));
		return {
			selected: items.filter(item => selected.has(item.id)).map(item => item.key),
			notSelected: items.filter(item => !selected.has(item.id)).map(item => item.key),
			collections: (pane.getSelectedCollections?.() || []).map(collectionJSON)
		};
	}

	// Attachments to rename for a reference: the attachment itself, or every
	// stored file attachment of a regular item.
	function renameTargets(item) {
		if (item.isRegularItem()) {
			return item.getAttachments()
				.map(id => Zotero.Items.get(id))
				.filter(child => child && !child.deleted && child.isStoredFileAttachment() && !child.isSnapshotAttachment());
		}
		if (!item.isAttachment() || item.isTopLevelItem()) {
			throw new Error(`Item ${item.key} is neither a regular item nor a child attachment`);
		}
		return [item];
	}

	// Mirrors Zotero's "Rename File from Parent Metadata", using the library's
	// file-renaming template, and never overwrites an existing file.
	async function renameAttachment(attachment, dryRun) {
		let entry = { key: attachment.key, parentKey: attachment.parentKey, oldName: attachment.attachmentFilename };
		if (!attachment.isStoredFileAttachment()) {
			return { ...entry, status: "skipped", reason: "only files in Zotero storage are renamed, not linked files or URLs" };
		}
		if (attachment.isSnapshotAttachment()) {
			return { ...entry, status: "skipped", reason: "web snapshots are not renamed" };
		}
		let parent = attachment.parentItem;
		let path = await attachment.getFilePathAsync();
		let baseName = Zotero.Attachments.getFileBaseNameFromItem(parent, { attachmentTitle: attachment.getField("title") });
		let ext = path
			? (Zotero.Attachments.getCorrectFileExtension?.(attachment) ?? Zotero.File.getExtension(path))
			: (entry.oldName.match(/\.([^.]+)$/)?.[1] || "");
		entry.newName = baseName + (ext ? "." + ext : "");
		entry.filePresent = !!path;
		if (entry.newName === entry.oldName) return { ...entry, status: "unchanged" };
		if (dryRun) return { ...entry, status: "planned" };

		let oldBaseName = entry.oldName.replace(/\.[^.]+$/, "");
		if (path) {
			// Positional booleans (overwrite=false, unique=true) work across Zotero versions.
			let renamed = await attachment.renameAttachmentFile(entry.newName, false, true);
			if (renamed !== true) {
				return { ...entry, status: "failed", reason: renamed === -1 ? "destination file exists" : "rename failed" };
			}
		}
		else {
			// Not downloaded locally: update the stored name, as Zotero does.
			attachment.attachmentFilename = entry.newName;
		}
		let title = attachment.getField("title").toLowerCase();
		if (title === oldBaseName.toLowerCase() || title === entry.oldName.toLowerCase()) {
			attachment.setAutoAttachmentTitle();
		}
		if (attachment.hasChanged()) await attachment.saveTx();
		return { ...entry, newName: attachment.attachmentFilename, status: "renamed" };
	}

	async function renameAttachments(input) {
		let refs = await getItems(input.items);
		if (!refs.length) throw new Error("No items given or selected");
		if (refs.length > 100) throw new Error("At most 100 items can be renamed per request");
		let attachments = new Map();
		for (let item of refs) {
			if (!Zotero.Libraries.get(item.libraryID).filesEditable) {
				throw new Error(`Files cannot be changed in library '${item.library.name}'`);
			}
			for (let attachment of renameTargets(item)) attachments.set(attachment.id, attachment);
		}
		let results = [];
		for (let attachment of attachments.values()) {
			try {
				results.push(await renameAttachment(attachment, !!input.dryRun));
			}
			catch (error) {
				results.push({ key: attachment.key, parentKey: attachment.parentKey, status: "failed", reason: error.message || String(error) });
			}
		}
		return results;
	}

	async function bookmarkAttachments(input) {
		let service = Zotero.LosslessOCRBookmarks;
		if (typeof service?.run !== "function") {
			throw new Error("Enable Lossless OCR for Zotero 1.9.0 or newer to generate PDF bookmarks.");
		}
		if (input.items !== undefined && (!Array.isArray(input.items) || !input.items.length)) {
			throw new Error("items must be a nonempty array of item references.");
		}
		if (input.apply !== undefined && typeof input.apply !== "boolean") {
			throw new Error("apply must be true or false.");
		}
		if (input.refresh !== undefined && typeof input.refresh !== "boolean") {
			throw new Error("refresh must be true or false.");
		}
		if (input.refresh && service.supportsRefresh !== true) {
			throw new Error("Update Lossless OCR for Zotero to 1.9.4 or newer for bookmark refresh.");
		}
		if (input.choices !== undefined && !Array.isArray(input.choices)) {
			throw new Error("choices must be an array of candidate IDs and levels.");
		}
		let items = await getItems(input.items);
		return service.run(items, { apply: input.apply === true, refresh: input.refresh === true, choices: input.choices });
	}

	// Upgrades this plugin in place from a locally built XPI, the same way the
	// Plugins window installs from a file; Zotero 7+ swaps it without a restart.
	// Only this plugin's own ID is accepted, and never an older version.
	async function updateBridge(input) {
		let path = String(input.path || "");
		let name = path.split("/").pop();
		if (!path.startsWith("/") || !ZCB_XPI_NAME.test(name)) {
			throw new Error("path must be an absolute path to a zotero-codex-bridge-<version>.xpi file");
		}
		let file = Zotero.File.pathToFile(path);
		if (!file.exists()) throw new Error(`XPI not found: ${path}`);

		let { AddonManager } = ChromeUtils.importESModule("resource://gre/modules/AddonManager.sys.mjs");
		let install = await AddonManager.getInstallForFile(file);
		if (!install || install.state !== AddonManager.STATE_DOWNLOADED || !install.addon) {
			install?.cancel();
			throw new Error(`Not a valid plugin XPI: ${path}`);
		}
		let { id, version: newVersion } = install.addon;
		let comparison = Services.vc.compare(newVersion, version);
		let problem = id !== addonID
			? `XPI is for '${id}', not this plugin ('${addonID}')`
			: comparison < 0 ? `Refusing to downgrade from ${version} to ${newVersion}`
			: comparison === 0 && !input.allowSameVersion ? `Version ${version} is already installed; pass allowSameVersion to reinstall`
			: null;
		if (problem) {
			install.cancel();
			throw new Error(problem);
		}
		// Installing shuts this copy of the bridge down, so answer first.
		Zotero.Promise.delay(250)
			.then(() => install.install())
			.catch(error => Zotero.logError(error));
		return { scheduled: true, id, fromVersion: version, toVersion: newVersion };
	}

	async function dispatch(action, input) {
		switch (action) {
			case "status":
				return actionStatus();

			case "libraries.list":
				return Zotero.Libraries.getAll().map(library => ({
					libraryID: library.libraryID,
					name: library.name,
					type: library.libraryType,
					editable: !!library.editable,
					filesEditable: !!library.filesEditable
				}));

			case "selection.get": {
				let pane = Zotero.getActiveZoteroPane();
				let items = pane?.getSelectedItems() || [];
				let collections = pane?.getSelectedCollections
					? pane.getSelectedCollections()
					: [pane?.getSelectedCollection()].filter(Boolean);
				return {
					items: items.map(item => input.children
						? itemJSON(item, { children: true, fullChildren: !!input.full })
						: renderItem(item, input)),
					collections: collections.map(collectionJSON)
				};
			}

			case "item.get":
				return itemJSON(await getItem(input.item), { children: !!input.children, fullChildren: !!input.full });

			case "items.get":
				return (await getItems(input.items)).map(
					item => itemJSON(item, { children: !!input.children, fullChildren: !!input.full })
				);

			case "items.find":
				return findItems(input);

			case "items.search": {
				let libraryID = getLibraryID(input.libraryID);
				let search = new Zotero.Search();
				search.libraryID = libraryID;
				if (input.query) search.addCondition(`quicksearch-${input.mode || "titleCreatorYear"}`, "contains", input.query);
				else search.addCondition("noChildren", "true");
				if (input.collection) search.addCondition("collectionID", "is", getCollection(input.collection, libraryID).id);
				if (input.tag) search.addCondition("tag", "is", input.tag);
				if (input.collection && input.recursive) search.addCondition("recursive", "true");
				if (input.itemType) search.addCondition("itemType", "is", input.itemType);
				if (input.includeDeleted) search.addCondition("includeDeleted", "true");
				let items = await Zotero.Items.getAsync([...new Set(await search.search())]);
				// Notes, attachments, and annotations stand for the item they belong to.
				if (!input.includeChildren && !input.itemType) {
					items = topLevelItems(items).filter(item => input.includeDeleted || !item.deleted);
				}
				items.sort((a, b) => (b.dateModified || "").localeCompare(a.dateModified || ""));
				let limit = Math.max(1, Math.min(Number(input.limit) || 20, 500));
				let offset = Math.max(0, Number(input.offset) || 0);
				return {
					total: items.length,
					...(offset ? { offset } : {}),
					items: items.slice(offset, offset + limit).map(item => renderItem(item, input))
				};
			}

			case "items.recent": {
				let libraryID = getLibraryID(input.libraryID);
				let limit = Math.max(1, Math.min(Number(input.limit) || 20, 500));
				let sql = "SELECT itemID FROM items WHERE libraryID=? AND itemID NOT IN (SELECT itemID FROM deletedItems)"
					+ " ORDER BY dateModified DESC LIMIT ? OFFSET ?";
				if (input.includeChildren) {
					let ids = await Zotero.DB.columnQueryAsync(sql, [libraryID, limit, 0]);
					return (await Zotero.Items.getAsync(ids)).map(item => renderItem(item, input));
				}
				// An annotated or newly attached paper counts as recently changed.
				let found = new Map();
				for (let offset = 0, chunk = 200; found.size < limit; offset += chunk) {
					let ids = await Zotero.DB.columnQueryAsync(sql, [libraryID, chunk, offset]);
					for (let item of topLevelItems(await Zotero.Items.getAsync(ids))) {
						if (!item.deleted && !found.has(item.id) && found.size < limit) found.set(item.id, item);
					}
					if (ids.length < chunk) break;
				}
				return [...found.values()].map(item => renderItem(item, input));
			}

			case "item.update": {
				let item = await getItem(input.item);
				let before = itemJSON(item);
				await applyPatch(item, input.patch);
				return updateResult(item, before, input.full);
			}

			case "items.update": {
				let updates = input.updates || [];
				if (!Array.isArray(updates) || !updates.length) throw new Error("updates must be a non-empty array");
				if (updates.length > 100) throw new Error("At most 100 updates are allowed per request");
				let items = [];
				for (let [index, update] of updates.entries()) {
					try {
						let item = await getItem(update?.item, { allowSelected: false });
						validatePatch(item, update.patch);
						items.push(item);
					}
					catch (error) {
						throw new Error(`Update ${index} is invalid; no items were changed: ${error.message || error}`);
					}
				}
				let results = [];
				for (let [index, item] of items.entries()) {
					let before = itemJSON(item);
					try {
						await applyPatch(item, updates[index].patch);
					}
					catch (error) {
						let applied = results.map(result => result.key || result.after.key);
						throw new Error(
							`Update ${index} (item ${item.key}) failed after ${applied.length} item(s) were saved`
							+ `${applied.length ? ` [${applied.join(", ")}]` : ""}: ${error.message || error}`
						);
					}
					results.push(updateResult(item, before, input.full));
				}
				return results;
			}

			case "item.create": {
				let data = requireObject(input.data, "data");
				let item = new Zotero.Item(data.itemType || "document");
				item.libraryID = getLibraryID(input.libraryID);
				item.fromJSON(data, { strict: true });
				await item.saveTx();
				return itemJSON(item);
			}

			case "item.importPrepared": {
				let data = requireObject(input.data, "data");
				let libraryID = getLibraryID(input.libraryID);
				let library = Zotero.Libraries.get(libraryID);
				if (!library.editable) throw new Error(`Library '${library.name}' is not editable`);
				let attachments = attachmentSpecs(input.attachments, library);

				let itemType = data.itemType || "document";
				if (["attachment", "note", "annotation"].includes(itemType)) {
					throw new Error(`Prepared imports cannot create top-level '${itemType}' items`);
				}
				let item = new Zotero.Item(itemType);
				item.libraryID = libraryID;
				let itemData = { ...data };
				delete itemData.collections;
				item.fromJSON(itemData, { strict: true });
				if (input.collections) {
					if (!Array.isArray(input.collections)) throw new Error("collections must be an array");
					item.setCollections(input.collections.map(ref => getCollection(ref, libraryID).id));
				}
				await item.saveTx();

				let imported = [];
				try {
					for (let spec of attachments) {
						imported.push(await importAttachment(item, spec));
					}
				}
				catch (error) {
					await Zotero.Items.trashTx([item.id]);
					throw new Error(
						`Attachment import failed; the new parent item was moved to Trash: ${error.message || error}`
					);
				}
				return {
					item: itemJSON(item),
					attachments: imported.map(childSummary)
				};
			}

			case "item.attach": {
				let item = await getItem(input.item);
				if (!item.isRegularItem()) {
					throw new Error(`Item ${item.key} is a '${item.itemType}' item; attachments need a regular parent item`);
				}
				if (item.deleted) throw new Error(`Item ${item.key} is in the Trash`);
				let library = Zotero.Libraries.get(item.libraryID);
				if (!library.editable) throw new Error(`Library '${library.name}' is not editable`);
				let attachments = attachmentSpecs(input.attachments, library);
				if (!attachments.length) throw new Error("attachments must be a non-empty array");

				let imported = [];
				try {
					for (let spec of attachments) {
						imported.push(await importAttachment(item, spec));
					}
				}
				catch (error) {
					// Leave the parent as it was; earlier files from this request go to the Trash.
					if (imported.length) await Zotero.Items.trashTx(imported.map(attachment => attachment.id));
					throw new Error(
						`Attachment ${imported.length} failed`
						+ `${imported.length ? `; ${imported.length} attachment(s) added by this request were moved to Trash` : ""}`
						+ `: ${error.message || error}`
					);
				}
				return {
					item: itemJSON(item),
					attachments: imported.map(childSummary)
				};
			}

			case "items.trash": {
				// Without explicit refs, trash only a single selected item, never a whole selection.
				let items = input.items?.length ? await getItems(input.items) : [await getItem(null)];
				await Zotero.Items.trashTx(items.map(item => item.id));
				return items.map(item => ({ key: item.key, deleted: true }));
			}

			case "items.restore": {
				let items = await getItems(input.items);
				await Zotero.DB.executeTransaction(async () => {
					for (let item of items) {
						item.deleted = false;
						await item.save();
					}
				});
				return items.map(itemSummary);
			}

			case "collections.list": {
				let libraryID = getLibraryID(input.libraryID);
				let collections = (Zotero.Collections.getByLibrary(libraryID, true) || []).filter(c => !c.deleted);
				if (input.format !== "tree") {
					return collections.map(collectionJSON).sort((a, b) => a.name.localeCompare(b.name));
				}
				return collectionTree(collections, input);
			}

			case "collection.create": {
				let collection = new Zotero.Collection();
				collection.libraryID = getLibraryID(input.libraryID);
				collection.name = String(input.name || "").trim();
				if (!collection.name) throw new Error("Collection name is required");
				if (input.parent) collection.parentID = getCollection(input.parent, collection.libraryID).id;
				await collection.saveTx();
				return collectionJSON(collection);
			}

			case "collection.update": {
				let collection = getCollection(input.collection, input.libraryID);
				let before = collectionJSON(collection);
				if (input.name !== undefined) collection.name = String(input.name).trim();
				if (input.parent !== undefined) collection.parentID = input.parent ? getCollection(input.parent, collection.libraryID).id : false;
				if (input.deleted !== undefined) collection.deleted = !!input.deleted;
				await collection.saveTx();
				return { before, after: collectionJSON(collection) };
			}

			case "items.select":
				return selectItems(input);

			case "attachments.rename":
				return renameAttachments(input);

			case "attachments.bookmark":
				return bookmarkAttachments(input);

			case "bridge.update":
				return updateBridge(input);

			case "duplicates.find": {
				let libraryID = getLibraryID(input.libraryID);
				let duplicates = new Zotero.Duplicates(libraryID);
				await duplicates._findDuplicates();
				let allIDs = duplicates._sets.findAll(true);
				let seen = new Set();
				let groups = [];
				for (let id of allIDs) {
					if (seen.has(id)) continue;
					let ids = duplicates.getSetItemsByItemID(id);
					ids.forEach(value => seen.add(value));
					if (ids.length > 1) groups.push(ids);
				}
				let limit = Math.max(1, Math.min(Number(input.limit) || 20, 200));
				let offset = Math.max(0, Number(input.offset) || 0);
				let page = [];
				for (let ids of groups.slice(offset, offset + limit)) {
					page.push((await Zotero.Items.getAsync(ids)).map(item => renderItem(item, input)));
				}
				return { total: groups.length, ...(offset ? { offset } : {}), groups: page };
			}

			default:
				throw new Error(`Unknown action '${action}'`);
		}
	}

	class Endpoint {
		supportedMethods = ["GET", "POST"];
		supportedDataTypes = ["application/json"];

		async init(request) {
			let token = request.headers["x-codex-zotero-token"];
			if (!token || token !== bridgeToken) {
				return errorResponse(401, "unauthorized", "Missing or invalid bridge token");
			}

			let payload = request.method === "GET"
				? { action: request.searchParams.get("action") || "status", input: {} }
				: (request.data || {});
			if (!payload.action) return errorResponse(400, "missing_action", "Request action is required");
			try {
				if (payload.action !== "status" && !await waitForData()) {
					return errorResponse(
						503, "not_ready",
						"Zotero is still loading library data; nothing was changed. Retry shortly."
					);
				}
				let result = await dispatch(payload.action, payload.input || {});
				return jsonResponse(200, { ok: true, action: payload.action, result });
			}
			catch (error) {
				Zotero.logError(error);
				return errorResponse(400, "action_failed", error.message || String(error));
			}
		}
	}

	return { Endpoint };
}
