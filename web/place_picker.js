export default function placePicker({ parentElement, key, data, setStateValue }) {
    const input = parentElement.querySelector("input");
    const label = parentElement.querySelector("label");
    const list = parentElement.querySelector("ul");
    const picker = input.closest(".location-picker");
    input.id = `${key}-input`;
    list.id = `${key}-suggestions`;
    input.setAttribute("aria-controls", list.id);
    label.htmlFor = input.id;
    label.textContent = data.label;
    input.placeholder = data.placeholder;
    picker.querySelector(".location-actions").hidden = data.kind === "hotel";
    picker.querySelector(".locate-me").hidden = data.side !== "origin";

    if (!input.earlygoPicker) {
        const state = { rows: [], active: -1, timer: null, request: null, composing: false, dirty: false };
        input.earlygoPicker = state;
        input.value = data.value.text;

        const close = () => {
            clearTimeout(state.timer);
            state.request?.abort();
            state.rows = [];
            state.active = -1;
            list.replaceChildren();
            list.hidden = true;
            input.setAttribute("aria-expanded", "false");
            input.removeAttribute("aria-activedescendant");
        };

        const markActive = () => {
            [...list.children].forEach((row, index) => row.setAttribute("aria-selected", String(index === state.active)));
            if (state.active >= 0) {
                const active = list.children[state.active];
                input.setAttribute("aria-activedescendant", active.id);
                active.scrollIntoView({ block: "nearest" });
            }
        };

        const choose = row => {
            input.value = row.name;
            state.selected = row;
            state.dirty = false;
            state.write("value", { text: row.name, match_id: row.id, city: row.city });
            close();
        };
        bindMap(picker, input, state, place => {
            state.selected = place;
            state.dirty = false;
            input.value = place.text;
            close();
            state.write("value", place);
        });

        const render = (rows, note = "") => {
            state.rows = rows;
            list.replaceChildren(...rows.map((row, index) => {
                const option = document.createElement("li");
                option.id = `${list.id}-${index}`;
                option.setAttribute("role", "option");
                option.setAttribute("aria-selected", "false");
                const name = document.createElement("strong");
                name.textContent = row.name;
                option.append(name);
                const address = [...new Set([row.district || row.city, row.address].filter(Boolean))].join(" · ");
                if (address) {
                    const detail = document.createElement("small");
                    detail.textContent = address;
                    option.append(detail);
                }
                option.addEventListener("mousedown", event => event.preventDefault());
                option.addEventListener("click", () => choose(row));
                return option;
            }));
            if (note) {
                const message = document.createElement("li");
                message.className = "place-note";
                message.setAttribute("role", "status");
                message.textContent = note;
                list.append(message);
            }
            list.hidden = rows.length === 0 && !note;
            input.setAttribute("aria-expanded", String(!list.hidden));
        };

        const search = () => {
            close();
            const keyword = input.value.trim();
            if (keyword.length < 2) return;
            state.timer = setTimeout(async () => {
                const url = new URL(state.data.endpoint, window.location.origin);
                url.searchParams.set("q", keyword.slice(0, 80));
                url.searchParams.set("kind", state.data.kind);
                if (state.data.city) url.searchParams.set("city", state.data.city);
                const request = new AbortController();
                state.request = request;
                const current = () => !request.signal.aborted && input.isConnected
                    && document.activeElement === input && input.value.trim() === keyword;
                try {
                    const reply = await fetch(url, { signal: request.signal });
                    if (!reply.ok) throw new Error("Suggestions unavailable");
                    const rows = await reply.json();
                    const missing = state.data.mode === "cache" ? "回放未收录此地点，可保留输入" : "没有匹配地点，可保留输入";
                    if (current()) render(rows, rows.length ? "" : missing);
                } catch {
                    if (current()) render([], "地点建议暂不可用，可保留输入");
                }
            }, 430);
        };

        const edited = () => {
            state.selected = null;
            state.dirty = true;
            search();
        };
        const commit = () => {
            if (!state.dirty) return;
            state.dirty = false;
            state.write("value", { text: input.value.trim() });
        };
        input.addEventListener("compositionstart", () => { state.composing = true; close(); });
        input.addEventListener("compositionend", () => { state.composing = false; edited(); });
        input.addEventListener("input", () => { if (!state.composing) edited(); });
        input.addEventListener("focus", () => { if (!state.selected) search(); });
        input.addEventListener("blur", event => {
            close();
            if (!event.relatedTarget?.closest(".location-actions, .map-dialog")) commit();
        });
        picker.addEventListener("focusout", event => {
            if (event.target.closest(".location-actions") && !picker.contains(event.relatedTarget)) commit();
        });
        input.addEventListener("keydown", event => {
            if (event.isComposing || state.composing) return;
            if (event.key === "Escape") close();
            if (["ArrowDown", "ArrowUp"].includes(event.key) && state.rows.length) {
                event.preventDefault();
                const step = event.key === "ArrowDown" ? 1 : -1;
                const previous = state.active < 0 && step < 0 ? 0 : state.active;
                state.active = (previous + step + state.rows.length) % state.rows.length;
                markActive();
            }
            if (event.key === "Enter") {
                event.preventDefault();
                if (state.active >= 0) choose(state.rows[state.active]);
                else { close(); commit(); }
            }
        });
    }
    const state = input.earlygoPicker;
    state.write = setStateValue;
    state.data = data;
    if (document.activeElement !== input && input.value.trim() !== data.value.text) input.value = data.value.text;
}
