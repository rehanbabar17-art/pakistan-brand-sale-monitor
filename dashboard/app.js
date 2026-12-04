"use strict";

const DEFAULT_OWNER = "rehanbabar17-art";
const DEFAULT_REPO = "pakistan-brand-sale-monitor";
const STORAGE_KEY = "link-monitor-github-config";

const SOURCES = {
  brand: {
    configPath: "brands.json",
    statePath: "state/sale_state.json",
    historyPath: "state/sent_alerts.json",
    workflow: "sale-monitor.yml",
    statePrefix: "",
    label: "Brand"
  },
  price: {
    configPath: "prices.json",
    statePath: "state/daraz_price_state.json",
    historyPath: "state/daraz_price_history.json",
    workflow: "price-monitor.yml",
    statePrefix: "daraz::",
    label: "Price"
  },
  link: {
    configPath: "links.json",
    statePath: "state/link_state.json",
    historyPath: "state/link_history.json",
    workflow: "shared-link-monitor.yml",
    statePrefix: "link::",
    label: "Page"
  }
};

const state = {
  config: null,
  connected: false,
  searchQuery: "",
  brandFilter: "all",
  activeBrandModal: null,
  modalSearch: "",
  modalStock: "all",
  modalSort: "discount",
  data: {
    brand: emptySourceData(),
    price: emptySourceData(),
    link: emptySourceData()
  },
  installPrompt: null
};

const elements = {
  refreshButton: document.getElementById("refresh-button"),
  installButton: document.getElementById("install-button"),
  brandSearch: document.getElementById("brand-search"),
  brandSearchClear: document.getElementById("brand-search-clear"),
  saleSummaryBadge: document.getElementById("sale-summary-badge"),
  searchFeedback: document.getElementById("search-feedback"),
  brandsList: document.getElementById("brands-list"),
  connectionCard: document.getElementById("connection-card"),
  connectionForm: document.getElementById("connection-form"),
  connectionStatus: document.getElementById("connection-status"),
  ownerInput: document.getElementById("owner"),
  repositoryInput: document.getElementById("repository"),
  branchInput: document.getElementById("branch"),
  tokenInput: document.getElementById("token"),
  monitorForm: document.getElementById("monitor-form"),
  monitorList: document.getElementById("monitor-list"),
  checkSalesButton: document.getElementById("check-sales"),
  checkAdsButton: document.getElementById("check-ads"),
  checkPricesButton: document.getElementById("check-prices"),
  checkLinksButton: document.getElementById("check-links"),
  activityList: document.getElementById("activity-list"),
  activityCount: document.getElementById("activity-count"),
  settingsDetails: document.getElementById("settings-details"),
  disconnectButton: document.getElementById("disconnect-button"),
  toast: document.getElementById("toast"),
  productsModal: document.getElementById("products-modal"),
  modalBrandTitle: document.getElementById("modal-brand-title"),
  modalBrandSubtitle: document.getElementById("modal-brand-subtitle"),
  modalStoreLink: document.getElementById("modal-store-link"),
  modalCloseBtn: document.getElementById("modal-close-btn"),
  modalProductSearch: document.getElementById("modal-product-search"),
  modalStockFilters: document.getElementById("modal-stock-filters"),
  modalSortFilters: document.getElementById("modal-sort-filters"),
  modalProductsBody: document.getElementById("modal-products-body")
};

function emptySourceData() {
  return { items: [], sha: null, states: {}, history: [] };
}

function readConfig() {
  try {
    const value = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
    if (value && value.owner && value.repo) return value;
  } catch (error) {
    console.warn("Could not read stored configuration", error);
  }
  return null;
}

function saveConfig(config) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(config));
  state.config = config;
}

function clearConfig() {
  localStorage.removeItem(STORAGE_KEY);
  state.config = { owner: DEFAULT_OWNER, repo: DEFAULT_REPO, branch: "main", token: "" };
  state.connected = false;
}

function inferRepository() {
  const segments = location.pathname.split("/").filter(Boolean);
  if (location.hostname.endsWith(".github.io") && segments.length >= 1) {
    return { owner: location.hostname.split(".")[0], repo: segments[0] };
  }
  return { owner: DEFAULT_OWNER, repo: DEFAULT_REPO };
}

function encodePath(path) {
  return path.split("/").map(part => encodeURIComponent(part)).join("/");
}

function decodeBase64Unicode(value) {
  const bytes = Uint8Array.from(atob(value.replace(/\s/g, "")), character => character.charCodeAt(0));
  return new TextDecoder().decode(bytes);
}

function encodeBase64Unicode(value) {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  bytes.forEach(byte => binary += String.fromCharCode(byte));
  return btoa(binary);
}

async function api(path, options = {}) {
  const headers = {
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28"
  };
  if (state.config?.token) {
    headers.Authorization = `Bearer ${state.config.token}`;
  }
  if (options.body !== undefined) headers["Content-Type"] = "application/json";

  const response = await fetch(`https://api.github.com${path}`, {
    ...options,
    headers,
    body: options.body && typeof options.body !== "string" ? JSON.stringify(options.body) : options.body
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const payload = await response.json();
      if (payload.message) message = payload.message;
    } catch (_) { /* keep status text */ }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return response;
}

async function fetchJsonFile(path, { preferApi = false } = {}) {
  const cfg = state.config || { owner: DEFAULT_OWNER, repo: DEFAULT_REPO, branch: "main", token: "" };
  const branch = cfg.branch || "main";
  const rawUrl = `https://raw.githubusercontent.com/${cfg.owner}/${cfg.repo}/${branch}/${path}?_=${Date.now()}`;

  // For public read-only requests without a PAT, raw.githubusercontent.com avoids GitHub API
  // 60 req/hr rate limits and the 1 MB /contents/ blob limit.
  if (!cfg.token && !preferApi) {
    try {
      const rawResp = await fetch(rawUrl);
      if (rawResp.ok) {
        return { value: await rawResp.json(), sha: null };
      }
    } catch (_) {
      // Fall through to GitHub API
    }
  }

  try {
    const query = new URLSearchParams({ ref: branch, _: Date.now().toString() });
    const response = await api(`/repos/${cfg.owner}/${cfg.repo}/contents/${encodePath(path)}?${query}`);
    const payload = await response.json();
    if (payload.content) {
      const value = JSON.parse(decodeBase64Unicode(payload.content));
      return { value, sha: payload.sha };
    }
    if (payload.download_url) {
      const dlResp = await fetch(`${payload.download_url}?_=${Date.now()}`);
      if (dlResp.ok) {
        return { value: await dlResp.json(), sha: payload.sha };
      }
    }
    throw new Error("Empty content payload");
  } catch (err) {
    const rawResp = await fetch(rawUrl);
    if (!rawResp.ok) {
      const error = new Error(`Could not load ${path}`);
      error.status = rawResp.status;
      throw error;
    }
    return { value: await rawResp.json(), sha: null };
  }
}

async function writeJsonFile(path, value, message) {
  if (!state.config?.token) throw new Error("Add your GitHub PAT in the GitHub PAT tab first");
  let sha = null;
  try {
    const existing = await fetchJsonFile(path, { preferApi: true });
    sha = existing.sha;
  } catch (error) {
    if (error.status !== 404) throw error;
  }

  const body = {
    message,
    content: encodeBase64Unicode(`${JSON.stringify(value, null, 2)}\n`),
    branch: state.config.branch || "main"
  };
  if (sha) body.sha = sha;
  await api(`/repos/${state.config.owner}/${state.config.repo}/contents/${encodePath(path)}`, {
    method: "PUT",
    body
  });
  return { sha };
}

async function dispatchWorkflow(workflow) {
  if (!state.config?.token) throw new Error("Add your GitHub PAT in the GitHub PAT tab to trigger scans");
  await api(`/repos/${state.config.owner}/${state.config.repo}/actions/workflows/${encodeURIComponent(workflow)}/dispatches`, {
    method: "POST",
    body: { ref: state.config.branch || "main" }
  });
}

function extractMaxDiscount(discounts = [], summary = "") {
  let max = 0;
  for (const text of [...discounts, summary]) {
    const matches = String(text).matchAll(/(\d{1,3}(?:\.\d+)?)\s*%/g);
    for (const m of matches) {
      const v = parseFloat(m[1]);
      if (v > 0 && v <= 95 && v > max) max = v;
    }
  }
  return max;
}

function extractProductCount(st) {
  if (!st) return 0;
  if (typeof st.sale_product_count === "number" && st.sale_product_count > 0) return st.sale_product_count;
  const m = String(st.summary || "").match(/\((\d+)\s+products\s+on\s+sale\)/i);
  if (m) return parseInt(m[1], 10);
  return typeof st.product_count === "number" ? st.product_count : 0;
}

function getBrandItems() {
  const brandStates = state.data.brand.states || {};
  const configured = state.data.brand.items.length
    ? state.data.brand.items
    : Object.keys(brandStates)
        .filter(k => k !== "tijara_top_deals" && k !== "salesiren_top_deals" && !k.includes("::"))
        .map(name => ({ name, url: brandStates[name]?.url || "", category: brandStates[name]?.category || "Fashion & Apparel" }));

  const tracked = configured
    .filter(b => !b.name.includes("Brand Tijara"))
    .map(b => {
      const st = brandStates[b.name] || {};
      const discounts = Array.isArray(st.discounts) ? st.discounts : [];
      const maxDiscount = extractMaxDiscount(discounts, st.summary || "");
      const productCount = extractProductCount(st);
      const active = Boolean(st.active || productCount > 0 || maxDiscount > 0 || (st.ads && st.ads.active));
      const ads = st.ads || null;
      const category = b.category || st.category || "Retail";
      const saleItems = Array.isArray(st.sale_items) ? st.sale_items : [];
      const cardPromos = Array.isArray(st.card_promos) ? st.card_promos : [];
      return {
        name: b.name,
        category,
        url: st.url || b.url,
        active,
        maxDiscount,
        discounts,
        productCount,
        saleItems,
        cardPromos,
        summary: st.summary || (ads && ads.active ? `Active Ads: ${ads.discounts?.join(", ") || "Campaign running"}` : `${b.name} Official`),
        checked_at: st.checked_at || "",
        ads,
        isAggregator: false
      };
    });

  const agg = [];
  const tijara = brandStates.tijara_top_deals || {};
  for (const [, val] of Object.entries(tijara)) {
    if (Array.isArray(val) && val.length >= 2) {
      agg.push({
        name: `${val[0]} (via Brand Tijara)`,
        category: "Fashion & Apparel",
        url: "https://www.brandtijara.com/brands-on-sale",
        active: true,
        maxDiscount: Number(val[1]) || 0,
        discounts: [`Up to ${val[1]}% off`],
        productCount: 0,
        summary: `${val[0]} — Up to ${val[1]}% off on Brand Tijara`,
        checked_at: "",
        isAggregator: true
      });
    }
  }
  const siren = brandStates.salesiren_top_deals || {};
  for (const [, val] of Object.entries(siren)) {
    if (Array.isArray(val) && val.length >= 2) {
      agg.push({
        name: `${val[0]} (via Sale Siren)`,
        category: "Fashion & Apparel",
        url: "https://salesiren.pk/",
        active: !val[2],
        maxDiscount: Number(val[1]) || 0,
        discounts: [`Up to ${val[1]}% off`],
        productCount: 0,
        summary: `${val[0]} — Up to ${val[1]}% off on Sale Siren`,
        checked_at: "",
        isAggregator: true
      });
    }
  }

  return { tracked, agg };
}

function normalizeSearchText(text) {
  return String(text || "")
    .toLowerCase()
    .replace(/['’`]/g, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function matchesBrandSearch(item, rawQuery) {
  const normQuery = normalizeSearchText(rawQuery);
  if (!normQuery) return true;
  const compactQuery = normQuery.replace(/\s+/g, "");
  const tokens = normQuery.split(/\s+/).filter(Boolean);

  const productTitles = Array.isArray(item.saleItems)
    ? item.saleItems.slice(0, 30).map(p => p.title || "").join(" ")
    : "";
  const cardPromoText = Array.isArray(item.cardPromos)
    ? item.cardPromos.map(cp => `${cp.provider || ""} ${cp.details || ""} ${cp.excerpt || ""}`).join(" ")
    : "";
  const rawHay = `${item.name || ""} ${item.url || ""} ${item.category || ""} ${item.summary || ""} ${(item.discounts || []).join(" ")} ${cardPromoText} ${productTitles}`;
  const normHay = normalizeSearchText(rawHay);
  const compactHay = normHay.replace(/\s+/g, "");

  if (normHay.includes(normQuery) || compactHay.includes(compactQuery)) {
    return true;
  }
  return tokens.every(token => normHay.includes(token) || compactHay.includes(token));
}

function setActiveFilterButton(filterValue) {
  state.brandFilter = filterValue || "all";
  document.querySelectorAll(".filter-bar .filter-btn").forEach(b => {
    b.classList.toggle("active", b.dataset.filter === state.brandFilter);
  });
}

function renderBrandSales() {
  const { tracked, agg } = getBrandItems();
  const activeCount = tracked.filter(b => b.active).length;
  const adsCount = tracked.filter(b => b.ads && b.ads.active).length;
  if (elements.saleSummaryBadge) {
    elements.saleSummaryBadge.textContent = `${activeCount}/${tracked.length} On Sale · ${adsCount} with FB/Google Ads`;
  }

  const q = state.searchQuery.trim();
  if (elements.brandSearchClear) {
    elements.brandSearchClear.classList.toggle("hidden", !q);
  }

  let pool = state.brandFilter === "aggregators" ? agg : tracked;
  if (q && state.brandFilter !== "aggregators") {
    pool = [...tracked, ...agg];
  }

  const applyFilter = (items, filter) => items.filter(item => {
    if (filter === "active") return item.active;
    if (filter === "card_promos") return Array.isArray(item.cardPromos) && item.cardPromos.length > 0;
    if (filter === "ads") return item.ads && item.ads.active;
    if (filter === "food") return item.category === "Food & Dining";
    if (filter === "banks") return item.category === "Banks & Cards";
    if (filter === "top50") return item.active && item.maxDiscount >= 50;
    if (filter === "top60") return item.active && item.maxDiscount >= 60;
    if (filter === "inactive") return !item.active;
    return true;
  });

  const searchMatches = q ? pool.filter(item => matchesBrandSearch(item, q)) : pool;
  let filtered = applyFilter(searchMatches, state.brandFilter);
  let expandedAcrossAll = false;

  // If the user searched for a brand that exists outside their currently selected filter chip,
  // show matches across all brands instead of showing a confusing empty result.
  if (q && !filtered.length && state.brandFilter !== "all") {
    const allPool = [...tracked, ...agg];
    const allMatches = allPool.filter(item => matchesBrandSearch(item, q));
    if (allMatches.length) {
      filtered = allMatches;
      expandedAcrossAll = true;
    }
  }

  filtered = filtered.slice().sort((a, b) => {
    if (q) {
      const aName = normalizeSearchText(a.name);
      const bName = normalizeSearchText(b.name);
      const nq = normalizeSearchText(q);
      const aExact = aName.includes(nq) || aName.replace(/\s+/g, "").includes(nq.replace(/\s+/g, ""));
      const bExact = bName.includes(nq) || bName.replace(/\s+/g, "").includes(nq.replace(/\s+/g, ""));
      if (aExact !== bExact) return aExact ? -1 : 1;
      if (a.isAggregator !== b.isAggregator) return a.isAggregator ? 1 : -1;
    }
    if (a.active !== b.active) return a.active ? -1 : 1;
    if (b.productCount !== a.productCount) return b.productCount - a.productCount;
    return b.maxDiscount - a.maxDiscount;
  });

  if (q) {
    elements.searchFeedback.classList.remove("hidden");
    const onSaleMatches = filtered.filter(i => i.active).length;
    const scopeNote = expandedAcrossAll ? ` (expanded across all brands)` : "";
    elements.searchFeedback.innerHTML = filtered.length
      ? `<strong>${filtered.length}</strong> match(es) for "${escapeHtml(state.searchQuery)}"${scopeNote} — <strong>${onSaleMatches}</strong> currently on sale / running ads.`
      : `No brand matched "${escapeHtml(state.searchQuery)}".`;
  } else {
    elements.searchFeedback.classList.add("hidden");
  }

  if (!filtered.length) {
    elements.brandsList.innerHTML = `<div class="empty">No matching brands found.</div>`;
    return;
  }

  elements.brandsList.innerHTML = filtered.map(brand => {
    const saleItems = Array.isArray(brand.saleItems) ? brand.saleItems : [];
    const inStockCount = saleItems.filter(i => i.in_stock).length;
    const previewHtml = saleItems.length > 0 ? `
      <div class="product-preview-box">
        <div class="product-preview-head">
          <span>Top Discounted Products (${inStockCount} in stock)</span>
          <button type="button" class="mini-button open-products-btn" data-brand="${escapeAttribute(brand.name)}" style="padding:2px 8px;min-height:26px;font-size:11px;color:#38bdf8;border-color:#38bdf8;">View All (${saleItems.length})</button>
        </div>
        ${saleItems.slice(0, 2).map(item => {
          const sizesStr = Array.isArray(item.sizes) && item.sizes.length ? item.sizes.slice(0, 3).join(", ") : "Standard";
          const stockLabel = item.in_stock ? `In Stock (${escapeHtml(sizesStr)})` : "Sold Out";
          const stockColor = item.in_stock ? "#34d399" : "#fb7185";
          return `
            <a class="product-preview-item" href="${escapeAttribute(item.url)}" target="_blank" rel="noopener noreferrer">
              <div style="min-width:0;flex:1;">
                <div class="product-preview-title">${escapeHtml(item.title)}</div>
                <div class="product-preview-sub">
                  <strong style="color:#34d399;">Rs.${Number(item.sale_price || 0).toLocaleString()}</strong>
                  <span style="text-decoration:line-through;margin-left:4px;">Rs.${Number(item.original_price || 0).toLocaleString()}</span>
                  · <span style="color:${stockColor};font-weight:600;">${stockLabel}</span>
                </div>
              </div>
              <strong style="color:#38bdf8;white-space:nowrap;font-size:.82rem;">-${escapeHtml(item.discount_pct)}%</strong>
            </a>
          `;
        }).join("")}
      </div>
    ` : "";

    const cardPromos = Array.isArray(brand.cardPromos) ? brand.cardPromos : [];
    const cardPromosHtml = cardPromos.length > 0 ? `
      <div class="card-promo-box">
        <div class="card-promo-title">💳 Card &amp; Bank Promo (${cardPromos.length})</div>
        ${cardPromos.map(cp => `
          <div class="card-promo-row">${escapeHtml(cp.details || `${cp.discount_pct}% OFF with ${cp.provider}`)}</div>
          ${cp.excerpt ? `<div class="card-promo-sub">${escapeHtml(cp.excerpt)}</div>` : ""}
        `).join("")}
      </div>
    ` : "";

    return `
      <article class="monitor-card">
        <div>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <h3 class="monitor-name">${escapeHtml(brand.name)}</h3>
            <span style="font-size:11px;color:#94a3b8;font-weight:500;">${escapeHtml(brand.category || "")}</span>
          </div>
          <div class="monitor-meta">
            <span class="chip ${brand.active ? "sale-on" : "sale-off"}">${brand.active ? "SALE / ADS ACTIVE" : "NO ACTIVE SALE"}</span>
            ${brand.maxDiscount > 0 ? `<span class="chip changed">Up to ${brand.maxDiscount}% OFF</span>` : ""}
            ${cardPromos.map(cp => `<span class="chip" style="background:rgba(245,158,11,0.2);color:#fbbf24;border:1px solid rgba(245,158,11,0.4);">💳 ${escapeHtml(cp.provider)} ${escapeHtml(cp.discount_pct)}% OFF</span>`).join("")}
            ${brand.productCount > 0 ? `<span class="chip">${brand.productCount.toLocaleString()} products on sale</span>` : ""}
            ${brand.ads && brand.ads.active ? `<span class="chip" style="background:rgba(59,130,246,0.15);color:#60a5fa;border-color:rgba(59,130,246,0.3);">📢 Ads Active (${brand.ads.meta_count || 0} Meta / ${brand.ads.google_count || 0} Google)</span>` : ""}
          </div>
          <div class="monitor-current">${escapeHtml(brand.summary)}</div>
          ${brand.checked_at ? `<div class="monitor-last">Checked ${formatDate(brand.checked_at)}</div>` : ""}
          ${cardPromosHtml}
          ${previewHtml}
        </div>
        <div class="monitor-actions">
          ${saleItems.length > 0 ? `<button type="button" class="products-button open-products-btn" data-brand="${escapeAttribute(brand.name)}">Sale Products (${saleItems.length})</button>` : ""}
          <a class="mini-button" style="display:flex;align-items:center;justify-content:center;text-decoration:none;" href="${escapeAttribute(brand.url)}" target="_blank" rel="noopener noreferrer">Visit Store</a>
        </div>
      </article>
    `;
  }).join("");

  elements.brandsList.querySelectorAll(".open-products-btn").forEach(btn => {
    btn.addEventListener("click", () => openProductsModal(btn.dataset.brand));
  });
}

function openProductsModal(brandName) {
  const { tracked } = getBrandItems();
  const brand = tracked.find(b => b.name === brandName);
  if (!brand || !Array.isArray(brand.saleItems) || !brand.saleItems.length) return;
  state.activeBrandModal = brand;
  state.modalSearch = "";
  state.modalStock = "all";
  state.modalSort = "discount";
  if (elements.modalProductSearch) elements.modalProductSearch.value = "";
  elements.productsModal?.classList.remove("hidden");
  renderProductsModal();
}

function closeProductsModal() {
  state.activeBrandModal = null;
  elements.productsModal?.classList.add("hidden");
}

function renderProductsModal() {
  const brand = state.activeBrandModal;
  if (!brand || !elements.productsModal) return;
  const items = Array.isArray(brand.saleItems) ? brand.saleItems : [];
  const inStockCount = items.filter(i => i.in_stock).length;
  const soldOutCount = items.length - inStockCount;

  elements.modalBrandTitle.textContent = `${brand.name} — Sale Products (Up to ${brand.maxDiscount}% OFF)`;
  elements.modalBrandSubtitle.innerHTML = `Showing <strong>${items.length}</strong> top discounted items (<span style="color:#34d399;font-weight:700;">${inStockCount} in stock</span> · <span>${soldOutCount} sold out</span>) out of ${Number(brand.productCount || items.length).toLocaleString()} total sale products`;
  elements.modalStoreLink.href = brand.url;

  if (elements.modalStockFilters) {
    elements.modalStockFilters.innerHTML = `
      <button type="button" class="filter-btn ${state.modalStock === "all" ? "active" : ""}" data-stock="all">All (${items.length})</button>
      <button type="button" class="filter-btn ${state.modalStock === "in_stock" ? "active" : ""}" data-stock="in_stock">In Stock (${inStockCount})</button>
      <button type="button" class="filter-btn ${state.modalStock === "sold_out" ? "active" : ""}" data-stock="sold_out">Sold Out (${soldOutCount})</button>
    `;
    elements.modalStockFilters.querySelectorAll("button").forEach(btn => {
      btn.addEventListener("click", () => {
        state.modalStock = btn.dataset.stock;
        renderProductsModal();
      });
    });
  }

  if (elements.modalSortFilters) {
    elements.modalSortFilters.querySelectorAll("button").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.sort === state.modalSort);
    });
  }

  const q = state.modalSearch.trim().toLowerCase();
  const filtered = items
    .filter(item => {
      if (state.modalStock === "in_stock" && !item.in_stock) return false;
      if (state.modalStock === "sold_out" && item.in_stock) return false;
      if (q) {
        const hay = `${item.title || ""} ${(item.sizes || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    })
    .slice()
    .sort((a, b) => {
      if (state.modalSort === "price_asc") return (a.sale_price || 0) - (b.sale_price || 0);
      if (state.modalSort === "savings") {
        return ((b.original_price || 0) - (b.sale_price || 0)) - ((a.original_price || 0) - (a.sale_price || 0));
      }
      if (a.in_stock !== b.in_stock && state.modalStock === "all") return a.in_stock ? -1 : 1;
      return (b.discount_pct || 0) - (a.discount_pct || 0);
    });

  if (!filtered.length) {
    elements.modalProductsBody.innerHTML = `<div class="empty">No sale products matched your filter. Try switching to "All" or clearing the search box.</div>`;
    return;
  }

  elements.modalProductsBody.innerHTML = `
    <div style="overflow-x:auto;">
      <table class="products-table">
        <thead>
          <tr>
            <th>Product Name</th>
            <th class="num-col">% Off</th>
            <th class="num-col">Sale Price</th>
            <th class="num-col">Original Price</th>
            <th>Sizes</th>
            <th>Availability</th>
            <th class="num-col">Link</th>
          </tr>
        </thead>
        <tbody>
          ${filtered.map(item => {
            const sizes = Array.isArray(item.sizes) && item.sizes.length ? item.sizes.join(" · ") : "Standard";
            return `
              <tr>
                <td style="font-weight:650;max-width:260px;">${escapeHtml(item.title)}</td>
                <td class="num-col" style="color:#38bdf8;font-weight:750;">${escapeHtml(item.discount_pct)}% OFF</td>
                <td class="num-col" style="color:#34d399;font-weight:750;">Rs. ${Number(item.sale_price || 0).toLocaleString()}</td>
                <td class="num-col" style="color:#94a6bf;text-decoration:line-through;">Rs. ${Number(item.original_price || 0).toLocaleString()}</td>
                <td style="color:#cbd5e1;max-width:190px;">${escapeHtml(sizes)}</td>
                <td>${item.in_stock ? `<span class="badge-instock">✓ In Stock</span>` : `<span class="badge-soldout">✕ Sold Out</span>`}</td>
                <td class="num-col"><a class="mini-button" style="display:inline-flex;align-items:center;padding:4px 10px;min-height:28px;text-decoration:none;" href="${escapeAttribute(item.url)}" target="_blank" rel="noopener noreferrer">View ↗</a></td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    </div>
  `;
}

function normalizeMonitor(kind, item) {
  const source = SOURCES[kind];
  const name = item.name || new URL(item.url).hostname.replace(/^www\./, "");
  const stateKey = `${source.statePrefix}${name}`;
  const current = state.data[kind].states[stateKey];
  return { kind, name, url: item.url, current };
}

function allMonitors() {
  return [
    ...state.data.price.items.map(item => normalizeMonitor("price", item)),
    ...state.data.link.items.map(item => normalizeMonitor("link", item))
  ];
}

function renderMonitors() {
  const monitors = allMonitors();
  if (!monitors.length) {
    elements.monitorList.innerHTML = `<div class="empty">No custom price/page watches yet. All ${state.data.brand.items.length} brands are shown in the Brand Sales tab.</div>`;
    return;
  }
  elements.monitorList.innerHTML = monitors.map((monitor, index) => `
    <article class="monitor-card" data-index="${index}">
      <div>
        <h3 class="monitor-name">${escapeHtml(monitor.name)}</h3>
        <div class="monitor-meta"><span class="chip">${SOURCES[monitor.kind].label}</span></div>
        <a class="monitor-url" href="${escapeAttribute(monitor.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(monitor.url)}</a>
        <div class="monitor-current">${escapeHtml(monitor.current?.summary || monitor.current?.price || "Baseline")}</div>
      </div>
    </article>
  `).join("");
}

function renderActivity() {
  const events = [
    ...state.data.price.history.map(event => ({ ...event, source: "price" })),
    ...state.data.link.history.map(event => ({ ...event, source: "link" }))
  ].sort((left, right) => String(right.checked_at).localeCompare(String(left.checked_at)));

  elements.activityCount.textContent = events.length ? `${events.length} events` : "";
  if (!events.length) {
    elements.activityList.innerHTML = `<div class="empty">All brand sale statuses are live in the Brand Sales tab.</div>`;
    return;
  }
  elements.activityList.innerHTML = events.slice(0, 100).map(event => `
    <article class="event-card">
      <div class="event-head">
        <span class="event-name">${escapeHtml(event.name)}</span>
        <span class="event-time">${formatDate(event.checked_at)}</span>
      </div>
      <p class="event-detail">${escapeHtml(event.summary || event.price || "Updated")}</p>
    </article>
  `).join("");
}

function fillSettings() {
  const cfg = state.config || { owner: DEFAULT_OWNER, repo: DEFAULT_REPO, branch: "main", token: "" };
  const rows = [
    ["Owner", cfg.owner],
    ["Repository", cfg.repo],
    ["Branch", cfg.branch],
    ["Mode", cfg.token ? `Authenticated (••••${cfg.token.slice(-4)})` : "Public Live GitHub Read"],
    ["Tracked Brands", state.data.brand.items.length]
  ];
  elements.settingsDetails.innerHTML = rows.map(([name, value]) => `<div><dt>${escapeHtml(name)}</dt><dd>${escapeHtml(String(value))}</dd></div>`).join("");
}

function renderAll() {
  renderBrandSales();
  renderMonitors();
  renderActivity();
  fillSettings();
}

async function loadSource(kind) {
  const source = SOURCES[kind];
  const optionalFile = async path => {
    try {
      return await fetchJsonFile(path);
    } catch (_) {
      return { value: null };
    }
  };
  const [configResult, stateResult, historyResult, adsConfigResult, adsStateResult] = await Promise.all([
    optionalFile(source.configPath),
    optionalFile(source.statePath),
    optionalFile(source.historyPath),
    kind === "brand" ? optionalFile("brands_ads.json") : Promise.resolve({ value: null }),
    kind === "brand" ? optionalFile("state/ads_state.json") : Promise.resolve({ value: null })
  ]);
  const rawConfig = configResult.value || {};
  let items = Array.isArray(rawConfig.brands)
    ? rawConfig.brands
    : (Array.isArray(rawConfig.links) ? rawConfig.links : []);

  let states = stateResult.value || {};

  if (kind === "brand") {
    const adsBrands = Array.isArray(adsConfigResult.value?.brands) ? adsConfigResult.value.brands : [];
    const adsStates = adsStateResult.value || {};

    const itemMap = new Map();
    items.forEach(b => itemMap.set(b.name.toLowerCase(), { ...b, category: b.category || "Fashion & Apparel" }));
    adsBrands.forEach(b => itemMap.set(b.name.toLowerCase(), { ...itemMap.get(b.name.toLowerCase()), ...b }));
    items = Array.from(itemMap.values());

    // Merge ads state into states
    for (const [brandName, adInfo] of Object.entries(adsStates)) {
      if (!states[brandName]) {
        states[brandName] = {
          url: adInfo.url || "",
          category: adInfo.category || "",
          active: Boolean(adInfo.has_sale_ads || adInfo.meta_ads_count > 0 || adInfo.google_ads_count > 0),
          discounts: adInfo.discounts || [],
          max_discount: adInfo.max_discount || 0,
          checked_at: adInfo.checked_at || "",
          ads: {
            active: Boolean(adInfo.has_sale_ads || adInfo.meta_ads_count > 0 || adInfo.google_ads_count > 0),
            meta_count: adInfo.meta_ads_count,
            google_count: adInfo.google_ads_count,
            discounts: adInfo.discounts,
            checked_at: adInfo.checked_at
          }
        };
      } else {
        states[brandName].ads = {
          active: Boolean(adInfo.has_sale_ads || adInfo.meta_ads_count > 0 || adInfo.google_ads_count > 0),
          meta_count: adInfo.meta_ads_count,
          google_count: adInfo.google_ads_count,
          discounts: adInfo.discounts,
          checked_at: adInfo.checked_at
        };
      }
    }
  }

  state.data[kind] = {
    items,
    sha: configResult.sha,
    states,
    history: Array.isArray(historyResult.value) ? historyResult.value : []
  };
}

async function refreshAll() {
  setLoading(true);
  try {
    await Promise.all([loadSource("brand"), loadSource("price"), loadSource("link")]);
    renderAll();
  } finally {
    setLoading(false);
  }
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>'"]/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;"
  })[c]);
}

function escapeAttribute(value) {
  return escapeHtml(value).replace(/`/g, "&#96;");
}

function formatDate(value) {
  if (!value) return "";
  const date = new Date(value);
  return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

let toastTimer;
function toast(message, type = "") {
  elements.toast.textContent = message;
  elements.toast.className = `toast show ${type}`.trim();
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => elements.toast.classList.remove("show"), 4200);
}

function setLoading(loading) {
  elements.refreshButton.disabled = loading;
  elements.refreshButton.textContent = loading ? "…" : "↻";
}

function handleBrandSearchInput(value) {
  state.searchQuery = String(value ?? "");
  renderBrandSales();
}

["input", "search", "change", "keyup"].forEach(evtName => {
  elements.brandSearch?.addEventListener(evtName, event => {
    handleBrandSearchInput(event.target.value);
  });
});

elements.brandSearchClear?.addEventListener("click", () => {
  if (elements.brandSearch) {
    elements.brandSearch.value = "";
    elements.brandSearch.focus();
  }
  handleBrandSearchInput("");
});

document.querySelectorAll(".filter-bar .filter-btn").forEach(btn => btn.addEventListener("click", () => {
  setActiveFilterButton(btn.dataset.filter || "all");
  renderBrandSales();
}));

elements.connectionForm.addEventListener("submit", async event => {
  event.preventDefault();
  const cfg = {
    owner: elements.ownerInput.value.trim() || DEFAULT_OWNER,
    repo: elements.repositoryInput.value.trim() || DEFAULT_REPO,
    branch: elements.branchInput.value.trim() || "main",
    token: elements.tokenInput.value.trim()
  };
  saveConfig(cfg);
  elements.connectionStatus.className = `status-pill ${cfg.token ? "connected" : "pending"}`;
  elements.connectionStatus.textContent = cfg.token ? "PAT saved" : "Public read mode";
  await refreshAll();
  toast("Synced sale_state.json from GitHub");
});

elements.refreshButton.addEventListener("click", () => refreshAll().then(() => toast("Refreshed sale_state.json")).catch(err => toast(err.message, "error")));

elements.checkSalesButton?.addEventListener("click", async () => {
  try {
    await dispatchWorkflow(SOURCES.brand.workflow);
    toast("Brand sale monitor workflow triggered on GitHub!");
  } catch (error) { toast(error.message, "error"); }
});

elements.checkAdsButton?.addEventListener("click", async () => {
  try {
    await dispatchWorkflow("ads-monitor.yml");
    toast("Facebook & Google Ads monitor workflow triggered on GitHub!");
  } catch (error) { toast(error.message, "error"); }
});

elements.checkPricesButton?.addEventListener("click", async () => {
  try {
    await dispatchWorkflow(SOURCES.price.workflow);
    toast("Hourly price checker requested");
  } catch (error) { toast(error.message, "error"); }
});

elements.checkLinksButton?.addEventListener("click", async () => {
  try {
    await dispatchWorkflow(SOURCES.link.workflow);
    toast("Shared page checker requested");
  } catch (error) { toast(error.message, "error"); }
});

elements.monitorForm.addEventListener("submit", async event => {
  event.preventDefault();
  const formData = new FormData(event.target);
  const type = formData.get("type");
  const name = formData.get("name").trim();
  const url = formData.get("url").trim();
  try {
    if (type === "brand") {
      const next = [...state.data.brand.items, { name, url }];
      await writeJsonFile("brands.json", { brands: next }, `Add brand: ${name}`);
    } else {
      const kind = type === "content" ? "link" : "price";
      const next = [...state.data[kind].items, { name, url }];
      await writeJsonFile(SOURCES[kind].configPath, { links: next }, `Add ${kind}: ${name}`);
    }
    event.target.reset();
    await refreshAll();
    toast(`Added ${name}`);
  } catch (error) {
    toast(error.message, "error");
  }
});

document.querySelectorAll(".tab").forEach(tab => tab.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach(item => item.classList.toggle("active", item === tab));
  document.querySelectorAll(".panel").forEach(panel => panel.classList.toggle("active", panel.id === `${tab.dataset.tab}-panel`));
}));

elements.disconnectButton.addEventListener("click", () => {
  clearConfig();
  elements.tokenInput.value = "";
  renderAll();
  toast("Token cleared");
});

window.addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  state.installPrompt = event;
  elements.installButton.classList.remove("hidden");
});

elements.installButton.addEventListener("click", async () => {
  if (!state.installPrompt) return;
  state.installPrompt.prompt();
  await state.installPrompt.userChoice;
  state.installPrompt = null;
  elements.installButton.classList.add("hidden");
});

elements.modalCloseBtn?.addEventListener("click", closeProductsModal);
elements.productsModal?.addEventListener("click", event => {
  if (event.target === elements.productsModal) closeProductsModal();
});
elements.modalProductSearch?.addEventListener("input", event => {
  state.modalSearch = event.target.value;
  renderProductsModal();
});
elements.modalSortFilters?.querySelectorAll("button").forEach(btn => {
  btn.addEventListener("click", () => {
    state.modalSort = btn.dataset.sort;
    renderProductsModal();
  });
});

if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost")) {
  navigator.serviceWorker.register("./sw.js").catch(console.warn);
}

(async function initialize() {
  const inferred = inferRepository();
  state.config = readConfig() || { owner: inferred.owner, repo: inferred.repo, branch: "main", token: "" };
  elements.ownerInput.value = state.config.owner;
  elements.repositoryInput.value = state.config.repo;
  elements.branchInput.value = state.config.branch || "main";
  elements.tokenInput.value = state.config.token || "";
  elements.connectionStatus.className = `status-pill ${state.config.token ? "connected" : "pending"}`;
  elements.connectionStatus.textContent = state.config.token ? "Connected via PAT" : "Public read mode";
  if (elements.brandSearch?.value) {
    state.searchQuery = elements.brandSearch.value;
  }
  await refreshAll();
})();
