/* "Stock used at this branch": the manager ticks the items this branch
   actually buys and uses. Only those get low-stock alerts, appear in the
   low-stock warning and in the restock minimums. A new branch starts with
   nothing ticked, and the Overview asks the manager to choose first. */

import type { InventoryItem, MainCategory } from "../types";
import { t, tk, tkAll } from "../i18n";
import { normalize } from "../format";
import { MAIN_IDS } from "../catalog";
import { db, setTracked, user } from "../store";
import { $, esc, icon } from "../ui/dom";
import { qtyUnit } from "../ui/shared";
import { toast } from "../ui/toast";
import { rerender } from "../ui/app";

let chosen = new Set<string>();
let query = "";

export function freshTracking(): void {
  chosen = new Set(db.inventory.filter((i) => i.tracked).map((i) => i.id));
  query = "";
}

const matches = (i: InventoryItem, q: string): boolean => !q || [...tkAll(i.nameKey), ...i.aliases].some((x) => normalize(x).includes(q));

function groups(): string {
  const q = normalize(query.trim());
  const by = new Map<MainCategory, InventoryItem[]>();
  for (const i of db.inventory) {
    if (!matches(i, q)) continue;
    const list = by.get(i.main) ?? [];
    list.push(i);
    by.set(i.main, list);
  }
  if (!by.size) return `<p class="meta">${t("No item matches “{q}”.", { q: esc(query) })}</p>`;
  return MAIN_IDS.filter((m) => by.has(m)).map((m) => {
    const list = (by.get(m) ?? []).sort((a, b) => tk(a.nameKey).localeCompare(tk(b.nameKey)));
    const on = list.filter((i) => chosen.has(i.id)).length;
    const all = on === list.length;
    return `<fieldset class="trk-group">
      <legend><span>${esc(tk(`main.${m}`))} <small class="meta">${on}/${list.length}</small></span>
        <button type="button" class="btn small ghost" data-trk-all="${m}" aria-pressed="${all}">${all ? t("Untick all") : t("Tick all")}</button></legend>
      <ul class="trk-list">${list.map((i) => `<li><label class="trk-item${chosen.has(i.id) ? " on" : ""}">
        <input type="checkbox" data-trk="${esc(i.id)}" ${chosen.has(i.id) ? "checked" : ""}>
        <span>${esc(tk(i.nameKey))}${i.currentQuantity > 0 ? `<small>${t("{q} in stock", { q: qtyUnit(i.currentQuantity, i.unit) })}</small>` : ""}</span>
      </label></li>`).join("")}</ul>
    </fieldset>`;
  }).join("");
}

const saveLabel = (): string => `${icon("check")} ${t("Save ({n} items)", { n: chosen.size })}`;

export function trackingForm(): string {
  return `
    <form id="trackingForm" class="form" novalidate>
      <p class="meta">${t("Tick the stock this branch buys and uses. Only these items get low-stock alerts; you can change the list any time.")}</p>
      <div class="field"><label for="trkSearch">${t("Find an item")}</label>
        <input id="trkSearch" class="input" type="search" autocomplete="off" value="${esc(query)}" placeholder="${t("Search stock, e.g. “tom” for Tomato")}"></div>
      <div id="trkGroups" class="trk-groups">${groups()}</div>
      <div class="modal-foot">
        <small class="stamp">${icon("user")} ${t("Changes are saved by {name} ({id})", { name: esc(user().name), id: esc(user().userId) })}</small>
        <div class="form-actions"><button type="button" class="btn" data-action="modal-close">${t("Cancel")}</button>
          <button type="submit" class="btn primary" id="trkSave">${saveLabel()}</button></div>
      </div>
    </form>`;
}

export function mountTracking(): void {
  $<HTMLInputElement>("#trkSearch")?.focus();
}

function redrawGroups(focus?: string): void {
  const box = $("#trkGroups");
  if (box) box.innerHTML = groups();
  const b = $("#trkSave");
  if (b) b.innerHTML = saveLabel();
  if (focus) $<HTMLElement>(focus)?.focus();
}

document.addEventListener("input", (e) => {
  const el = e.target as HTMLInputElement;
  if (el.id !== "trkSearch") return;
  query = el.value;
  redrawGroups();
});

document.addEventListener("change", (e) => {
  const el = e.target as HTMLInputElement;
  const id = el.dataset?.trk;
  if (!id) return;
  if (el.checked) chosen.add(id); else chosen.delete(id);
  el.closest(".trk-item")?.classList.toggle("on", el.checked);
  redrawGroups(`[data-trk="${CSS.escape(id)}"]`);
});

document.addEventListener("click", (e) => {
  const el = (e.target as HTMLElement).closest<HTMLElement>("[data-trk-all]");
  if (!el) return;
  const m = el.dataset.trkAll as MainCategory;
  const q = normalize(query.trim());
  const list = db.inventory.filter((i) => i.main === m && matches(i, q));
  const all = list.every((i) => chosen.has(i.id));
  for (const i of list) { if (all) chosen.delete(i.id); else chosen.add(i.id); }
  redrawGroups(`[data-trk-all="${m}"]`);
});

export function submitTracking(close: () => void): void {
  const before = db.inventory.filter((i) => i.tracked).length;
  close();
  setTracked([...chosen]);
  rerender();
  toast(before ? t("Stock used here: {n} items", { n: chosen.size }) : t("{n} items chosen. Low-stock alerts now cover only these.", { n: chosen.size }));
}
