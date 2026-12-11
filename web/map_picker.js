const MAP_WIDTH = 760;
const MAP_HEIGHT = 420;
const FRAME_WIDTH = 1024;
const FRAME_HEIGHT = 768;

// The standard AMap Static Maps image uses a 512px world at zoom 0.
function offsetPoint([lon, lat], x, y, zoom) {
    const scale = 512 * 2 ** zoom;
    const worldY = Math.asinh(Math.tan(lat * Math.PI / 180)) - 2 * Math.PI * y / scale;
    const resultLon = ((lon + x * 360 / scale + 540) % 360) - 180;
    const resultLat = Math.atan(Math.sinh(worldY)) * 180 / Math.PI;
    return [resultLon, Math.max(-85, Math.min(85, resultLat))];
}

function offsetPixels([lon, lat], [targetLon, targetLat], zoom) {
    const scale = 512 * 2 ** zoom;
    const x = (((targetLon - lon + 540) % 360) - 180) * scale / 360;
    const y = (Math.asinh(Math.tan(lat * Math.PI / 180))
               - Math.asinh(Math.tan(targetLat * Math.PI / 180))) * scale / (2 * Math.PI);
    return [x, y];
}

function bindMap(picker, input, state, selectPlace) {
    const dialog = picker.querySelector(".map-dialog");
    const canvas = dialog.querySelector(".map-canvas");
    const pin = canvas.querySelector(".map-pin");
    const status = dialog.querySelector(".map-status");
    const help = picker.querySelector(".location-help");
    const locate = picker.querySelector(".locate-me");
    const confirm = dialog.querySelector(".map-confirm");
    const search = dialog.querySelector(".map-search");
    const matches = dialog.querySelector(".map-matches");
    let center, zoom, selection, drag, frame, timer;
    let frameRequest = 0;

    const showHelp = message => {
        help.textContent = message;
        help.hidden = !message;
    };
    const address = async (coordinates, system, exact) => {
        const response = await fetch(new URL("/places/point", state.data.endpoint), {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ coordinates, system, exact }),
        });
        if (!response.ok) throw new Error("Address unavailable");
        return await response.json();
    };
    const instructions = "拖动地图，滚轮缩放，点击选点";
    const paint = () => {
        if (frame) {
            const [x, y] = offsetPixels(center, frame.center, zoom);
            frame.image.style.transform = `translate(${x / FRAME_WIDTH * 100 - 50}%, ${y / FRAME_HEIGHT * 100 - 50}%) scale(${2 ** (zoom - frame.zoom)})`;
        }
        pin.hidden = !selection;
        if (selection) {
            const [x, y] = offsetPixels(center, selection.point, zoom);
            pin.style.left = `${x / MAP_WIDTH * 100 + 50}%`;
            pin.style.top = `${y / MAP_HEIGHT * 100 + 50}%`;
        }
    };
    const needsFrame = () => {
        if (!frame) return true;
        if (Math.abs(zoom - frame.zoom) >= 0.5) return true;
        const [x, y] = offsetPixels(center, frame.center, zoom);
        const scale = 2 ** (zoom - frame.zoom);
        return Math.abs(x) + MAP_WIDTH / 2 > FRAME_WIDTH * scale / 2 - 28
            || Math.abs(y) + MAP_HEIGHT / 2 > FRAME_HEIGHT * scale / 2 - 28;
    };
    const loadFrame = () => {
        if (!dialog.open || !needsFrame()) return;
        const view = { center, zoom: Math.round(zoom), image: new Image() };
        const request = ++frameRequest;
        const url = new URL("/places/map", state.data.endpoint);
        url.search = new URLSearchParams({ lon: center[0].toFixed(6), lat: center[1].toFixed(6), zoom: view.zoom });
        view.image.alt = "高德地图";
        view.image.draggable = false;
        if (!frame) status.textContent = "地图加载中…";
        view.image.onload = () => {
            if (request !== frameRequest || !dialog.open) return;
            frame?.image.remove();
            frame = view;
            paint();
            canvas.prepend(view.image);
            if (!selection && matches.hidden) status.textContent = instructions;
        };
        view.image.onerror = () => {
            if (request === frameRequest) status.textContent = "暂时无法加载更多地图，可搜索地点或重试";
        };
        view.image.src = url;
    };
    const scheduleFrame = () => {
        clearTimeout(timer);
        if (needsFrame()) timer = setTimeout(loadFrame, 260);
    };

    const mark = (x, y) => {
        if (!frame || confirm.getAttribute("aria-busy") === "true") return;
        selection = { point: offsetPoint(center, x - MAP_WIDTH / 2, y - MAP_HEIGHT / 2, zoom), exact: zoom >= 15 };
        paint();
        confirm.disabled = false;
        status.textContent = "已选点，点击「使用此位置」";
    };
    const zoomAt = (delta, x = 0, y = 0) => {
        if (!frame) return;
        const next = Math.min(17, Math.max(3, zoom + delta));
        if (next === zoom) return;
        center = offsetPoint(offsetPoint(center, x, y, zoom), -x, -y, next);
        zoom = next;
        paint();
        scheduleFrame();
    };
    canvas.addEventListener("pointerdown", event => {
        if (!frame || event.button !== 0) return;
        drag = { id: event.pointerId, x: event.clientX, y: event.clientY, center, bounds: canvas.getBoundingClientRect() };
        clearTimeout(timer);
        canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", event => {
        if (!drag || drag.id !== event.pointerId) return;
        const dx = drag.x - event.clientX;
        const dy = drag.y - event.clientY;
        if (!drag.moved && Math.hypot(dx, dy) <= 5) return;
        drag.moved = true;
        canvas.classList.add("is-panning");
        center = offsetPoint(drag.center, dx * MAP_WIDTH / drag.bounds.width, dy * MAP_HEIGHT / drag.bounds.height, zoom);
        paint();
    });
    const endDrag = () => {
        drag = null;
        canvas.classList.remove("is-panning");
        scheduleFrame();
    };
    canvas.addEventListener("pointercancel", endDrag);
    canvas.addEventListener("pointerup", event => {
        if (!drag || drag.id !== event.pointerId) return;
        if (!drag.moved) {
            const { bounds } = drag;
            mark((event.clientX - bounds.left) * MAP_WIDTH / bounds.width,
                 (event.clientY - bounds.top) * MAP_HEIGHT / bounds.height);
        }
        endDrag();
    });
    canvas.addEventListener("wheel", event => {
        if (!frame) return;
        event.preventDefault();
        const bounds = canvas.getBoundingClientRect();
        const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? MAP_HEIGHT : 1);
        zoomAt(Math.max(-0.7, Math.min(0.7, -delta / 240)),
               (event.clientX - bounds.left) * MAP_WIDTH / bounds.width - MAP_WIDTH / 2,
               (event.clientY - bounds.top) * MAP_HEIGHT / bounds.height - MAP_HEIGHT / 2);
    }, { passive: false });
    canvas.addEventListener("click", event => { if (!event.detail) mark(MAP_WIDTH / 2, MAP_HEIGHT / 2); });
    for (const button of dialog.querySelectorAll("[data-zoom]")) {
        button.addEventListener("click", () => zoomAt(Number(button.dataset.zoom)));
    }

    search.addEventListener("submit", async event => {
        event.preventDefault();
        const field = search.querySelector("input");
        const query = field.value.trim();
        if (query.length < 2) return;
        const submit = search.querySelector("button");
        submit.disabled = true;
        matches.hidden = true;
        status.textContent = "正在搜索地点…";
        try {
            const url = new URL(state.data.endpoint);
            url.searchParams.set("q", query.slice(0, 80));
            const response = await fetch(url);
            if (!response.ok) throw new Error("Search unavailable");
            const results = (await response.json()).filter(row => row.coordinates);
            if (field.value.trim() !== query || !dialog.open) return;
            matches.replaceChildren(...results.map(row => {
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = [row.name, row.district || row.city].filter(Boolean).join(" · ");
                button.addEventListener("click", () => {
                    center = row.coordinates;
                    zoom = 16;
                    selection = null;
                    confirm.disabled = true;
                    matches.hidden = true;
                    paint();
                    clearTimeout(timer);
                    loadFrame();
                });
                return button;
            }));
            matches.hidden = results.length === 0;
            status.textContent = results.length ? "选择地点可放大地图" : "没有查到可在地图上定位的地点";
        } catch {
            status.textContent = "地点搜索暂不可用，可直接在地图上选点";
        } finally {
            submit.disabled = false;
        }
    });

    picker.querySelector(".open-map").addEventListener("click", () => {
        if (state.data.mode !== "live") { showHelp("地图选点需切换到实时数据"); return; }
        if (dialog.open) return;
        const known = state.selected?.coordinates || (state.dirty ? null : state.data.value.coordinates);
        center = known || [104, 35];
        zoom = known ? 16 : 3;
        selection = null;
        confirm.disabled = true;
        paint();
        matches.hidden = true;
        const field = search.querySelector("input");
        field.value = input.value.trim();
        dialog.showModal();
        loadFrame();
        if (!known && field.value.length > 1) search.requestSubmit();
    });
    dialog.querySelector(".close-map").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
        clearTimeout(timer);
        frameRequest += 1;
        drag = null;
        frame?.image.remove();
        frame = null;
    });
    confirm.addEventListener("click", async () => {
        if (!selection) return;
        confirm.disabled = true;
        confirm.setAttribute("aria-busy", "true");
        try {
            const place = await address(selection.point, "amap", selection.exact);
            if (!dialog.open) return;
            dialog.close();
            selectPlace(place);
        } catch {
            status.textContent = "没有查到该点的地址，请重新选点";
            confirm.disabled = !selection;
        } finally {
            confirm.removeAttribute("aria-busy");
        }
    });

    locate.addEventListener("click", () => {
        if (state.data.mode !== "live") { showHelp("当前位置需切换到实时数据"); return; }
        if (!navigator.geolocation) { showHelp("浏览器无法定位，可输入出发地"); return; }
        locate.disabled = true;
        showHelp("正在定位…");
        navigator.geolocation.getCurrentPosition(async ({ coords }) => {
            try {
                const place = await address([coords.longitude, coords.latitude], "gps", coords.accuracy <= 35);
                if (input.isConnected && !input.closest("[inert]")) selectPlace(place);
                showHelp("");
            } catch {
                showHelp("没有查到当前位置，可在地图选点或输入出发地");
            } finally {
                locate.disabled = false;
            }
        }, () => {
            showHelp("定位未完成，请检查定位权限或输入出发地");
            locate.disabled = false;
        }, { enableHighAccuracy: true, timeout: 9000, maximumAge: 0 });
    });
}
