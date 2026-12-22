// Behaviour of the fixture site's pages. Single-page transitions (date
// change, showtime -> seat layout) update the URL with history.pushState,
// like a client-rendered site does; everything else is a normal link.
(function () {
  "use strict";

  const DATA = JSON.parse(document.getElementById("page-data").textContent || "{}");
  const PAGE = document.body.dataset.page;
  const norm = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]/g, " ").replace(/\s+/g, " ").trim();
  const el = (tag, attrs, text) => {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    if (text != null) node.textContent = text;
    return node;
  };

  // ── home: city popup ────────────────────────────────────────────────
  function home() {
    const input = document.querySelector('input[placeholder="Search for your city"]');
    input.addEventListener("input", () => {
      const q = norm(input.value);
      document.querySelectorAll(".city").forEach((a) => {
        a.hidden = q !== "" && !norm(a.textContent).includes(q);
      });
    });
  }

  // ── city home: search modal ─────────────────────────────────────────
  function explore() {
    const modal = document.getElementById("search-modal");
    const input = modal.querySelector("input");
    const results = document.getElementById("search-results");
    document.querySelector(".search-trigger").addEventListener("click", () => {
      modal.hidden = false;
      input.focus();
    });
    input.addEventListener("input", () => {
      const q = norm(input.value);
      results.replaceChildren();
      if (!q) return;
      DATA.movies.filter((m) => norm(m.title).includes(q)).forEach((m) => {
        const a = el("a", { href: m.href, class: "result" });
        a.appendChild(el("div", {}, m.title));
        a.appendChild(el("small", {}, "Movie"));
        results.appendChild(a);
      });
    });
  }

  // ── movie details: rating sheet, then format sheet ──────────────────
  function movie() {
    const rating = document.getElementById("rating-sheet");
    const format = document.getElementById("format-sheet");
    document.getElementById("book-btn").addEventListener("click", () => {
      if (DATA.ratingCheck) rating.hidden = false;
      else format.hidden = false;
    });
    document.getElementById("rating-continue").addEventListener("click", () => {
      rating.hidden = true;
      format.hidden = false;
    });
  }

  // ── showtimes: date strip + theatre listing ─────────────────────────
  function buytickets() {
    const venues = document.getElementById("venues");

    function render(ymd) {
      const day = DATA.dates[ymd];
      document.querySelectorAll(".date").forEach((d) => d.setAttribute("aria-selected", String(d.id === ymd)));
      venues.replaceChildren();
      day.venues.forEach((v) => {
        const box = el("div", { class: "venue", "data-venue": v.code });
        box.appendChild(el("h3", {}, v.name));
        const shows = el("div", { class: "shows" });
        v.shows.forEach((s) => {
          const b = el("div", {
            class: "showtime" + (s.available ? "" : " sold"),
            role: "button",
            tabindex: "0",
            "aria-disabled": s.available ? "false" : "true",
          }, s.time);
          if (!s.available) b.appendChild(el("small", {}, "Sold out"));
          else b.addEventListener("click", () => openSeatLayout({
            session: s.session, movie: DATA.movie.title, theatre: v.name,
            time: s.time, date: day.iso, dateLabel: day.label,
          }));
          shows.appendChild(b);
        });
        box.appendChild(shows);
        venues.appendChild(box);
      });
    }

    function openSeatLayout(show) {
      history.pushState({}, "", DATA.seatPath + show.session);
      document.title = show.movie + " - Select seats";
      document.body.dataset.page = "seat-layout";
      const app = el("div", { id: "app" });
      document.body.replaceChildren(app);
      seatLayout(app, show);
    }

    document.querySelectorAll(".date").forEach((d) => d.addEventListener("click", () => {
      history.pushState({}, "", DATA.basePath + d.id);
      render(d.id);
    }));
    render(DATA.selectedDate);
  }

  // ── seat layout: ticket count, then the seat canvas ─────────────────
  const SEAT = 22, GAP = 6, LEFT = 40, TOP = 20;
  const COLOURS = { free: "#FFFFFF", sold: "#D6D6D6", selected: "#1EA83C" };

  function seatLayout(app, show) {
    let quantity = null;
    let seats = null;
    let stage = null;

    const header = el("div", {
      class: "seat-header",
      "data-selected-theatre": show.theatre,
      "data-selected-showtime": show.time,
      "data-selected-date": show.date,
    });
    header.appendChild(el("strong", {}, show.movie));
    header.appendChild(el("span", {}, show.theatre + " | " + show.dateLabel + ", " + show.time));
    app.appendChild(header);

    const qty = el("div", { class: "overlay", id: "qty-popup" });
    const box = el("div", { class: "sheet", role: "dialog", "aria-modal": "true", "aria-label": "How many seats?" });
    box.appendChild(el("p", {}, "How many seats?"));
    const list = el("ul", { class: "qty" });
    for (let n = 1; n <= 10; n++) {
      const li = el("li", { id: "qty_" + n, "aria-selected": String(n === 2) }, String(n));
      li.addEventListener("click", () => list.querySelectorAll("li").forEach((x) => x.setAttribute("aria-selected", String(x === li))));
      list.appendChild(li);
    }
    box.appendChild(list);
    const go = el("div", { id: "btmcntbook", role: "button", tabindex: "0" }, "Select Seats");
    go.addEventListener("click", () => {
      quantity = Number(list.querySelector('li[aria-selected="true"]').textContent);
      qty.remove();
      build();
    });
    box.appendChild(go);
    qty.appendChild(box);
    app.appendChild(qty);

    const canvasBox = el("div", { id: "seat-canvas" });
    app.appendChild(canvasBox);
    app.appendChild(el("p", { class: "legend" }, "White: free | Grey: sold | Green: selected"));
    const footer = el("div", { class: "seat-footer" });
    const pay = el("button", { id: "pay-btn", type: "button", hidden: "" }, "");
    footer.appendChild(pay);
    app.appendChild(footer);

    fetch("/api/seat-layout/" + show.session + ".json")
      .then((r) => r.json())
      .then((body) => { seats = body.seats; build(); });

    function build() {
      if (stage || quantity == null || seats == null) return;
      const rows = [...new Set(seats.map((s) => s.row))];
      const widest = Math.max(...rows.map((r) => seats.filter((s) => s.row === r).length));
      stage = new Konva.Stage({
        container: canvasBox,
        width: LEFT + widest * (SEAT + GAP),
        height: TOP + rows.length * (SEAT + GAP),
      });
      const layer = new Konva.Layer();
      stage.add(layer);
      seats.forEach((s) => {
        const rect = new Konva.Rect({
          id: s.id, row: s.row, seatNumber: s.number, category: s.category, price: s.price,
          x: LEFT + (Number(s.number) - 1) * (SEAT + GAP),
          y: TOP + rows.indexOf(s.row) * (SEAT + GAP),
          width: SEAT, height: SEAT,
          fill: s.sold ? COLOURS.sold : COLOURS.free,
          name: s.sold ? "Sold" : "Available",
        });
        if (!s.sold) rect.on("click", () => toggle(rect));
        layer.add(rect);
      });
      stage.canvas.addEventListener("click", (e) => {
        const box = stage.canvas.getBoundingClientRect();
        const x = e.clientX - box.left, y = e.clientY - box.top;
        const hit = stage.find("Rect").find((n) => x >= n.attrs.x && x <= n.attrs.x + SEAT && y >= n.attrs.y && y <= n.attrs.y + SEAT);
        if (hit) hit.fire("click");
      });
      stage.draw();
    }

    function selected() {
      return stage.find("Rect").filter((n) => n.getAttr("selected") === true);
    }

    function toggle(rect) {
      if (rect.getAttr("selected") === true) {
        rect.setAttr("selected", false).setAttr("name", "Available").setAttr("fill", COLOURS.free);
      } else if (selected().length < quantity) {
        rect.setAttr("selected", true).setAttr("name", "Selected").setAttr("fill", COLOURS.selected);
      }
      stage.draw();
      const chosen = selected();
      const total = chosen.reduce((sum, n) => sum + n.getAttr("price"), 0);
      pay.textContent = "Pay ₹" + total;
      pay.hidden = chosen.length !== quantity;
    }
  }

  const pages = {
    home: home,
    explore: explore,
    movie: movie,
    buytickets: buytickets,
    "seat-layout": () => seatLayout(document.getElementById("app"), DATA.show),
  };
  if (pages[PAGE]) pages[PAGE]();
})();
