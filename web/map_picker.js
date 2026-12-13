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
    let center, zoom, selection, gesture, frame, timer, searchRequest;
    let frameRequest = 0;
    let moved = false;
    const pointers = new Map();
    const mobile = window.matchMedia("(max-width: 768px)");
    const visualViewport = window.visualViewport;

    const showHelp = message => {
        help.textContent = message;
        help.hidden = !message;
    };
    const placesUrl = path => new URL(path, new URL(state.data.endpoint, window.location.origin));
    const address = async (coordinates, system, exact) => {
        const response = await fetch(placesUrl("point"), {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ coordinates, system, exact }),
        });
        if (!response.ok) throw new Error("Address unavailable");
        return await response.json();
    };
    const instructions = () => window.matchMedia("(pointer: coarse)").matches
        ? "单指拖动，双指缩放，轻点选点"
        : "拖动地图，滚轮缩放，点击选点";
    const viewport = () => {
        const bounds = canvas.getBoundingClientRect();
        const scale = Math.max(bounds.width / MAP_WIDTH, bounds.height / (FRAME_HEIGHT - 160));
        return { bounds, scale, width: bounds.width / scale, height: bounds.height / scale };
    };
    const localPoint = ([x, y]) => {
        const { bounds, scale } = viewport();
        return [(x - bounds.left - bounds.width / 2) / scale, (y - bounds.top - bounds.height / 2) / scale];
    };
    const paint = () => {
        const view = viewport();
        if (frame) {
            const [x, y] = offsetPixels(center, frame.center, zoom);
            frame.image.style.width = `${FRAME_WIDTH * view.scale}px`;
            frame.image.style.transform = `translate(${x / FRAME_WIDTH * 100 - 50}%, ${y / FRAME_HEIGHT * 100 - 50}%) scale(${2 ** (zoom - frame.zoom)})`;
        }
        pin.hidden = !selection;
        if (selection) {
            const [x, y] = offsetPixels(center, selection.point, zoom);
            pin.style.left = `${x / view.width * 100 + 50}%`;
            pin.style.top = `${y / view.height * 100 + 50}%`;
        }
    };
    const needsFrame = () => {
        if (!frame) return true;
        if (Math.abs(zoom - frame.zoom) >= 0.5) return true;
        const [x, y] = offsetPixels(center, frame.center, zoom);
        const scale = 2 ** (zoom - frame.zoom);
        const { width, height } = viewport();
        return Math.abs(x) + width / 2 > FRAME_WIDTH * scale / 2 - 28
            || Math.abs(y) + height / 2 > FRAME_HEIGHT * scale / 2 - 28;
    };
    const loadFrame = () => {
        if (!dialog.open || !needsFrame()) return;
        const view = { center, zoom: Math.round(zoom), image: new Image() };
        const request = ++frameRequest;
        const url = placesUrl("map");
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
            if (!selection && matches.hidden) status.textContent = instructions();
        };
        view.image.onerror = () => {
            if (request === frameRequest) status.textContent = "暂时无法加载更多地图，可搜索地点或重试";
        };
        view.image.src = url;
    };
    const scheduleFrame = () => {
        clearTimeout(timer);
        if (!pointers.size && needsFrame()) timer = setTimeout(loadFrame, 270);
    };
    const resizeMap = new ResizeObserver(() => { if (dialog.open) paint(); });
    const fitVisibleViewport = () => {
        if (!visualViewport || !mobile.matches) return;
        dialog.style.setProperty("--map-vp-top", `${visualViewport.offsetTop}px`);
        dialog.style.setProperty("--map-vp-height", `${visualViewport.height}px`);
    };

    const mark = (x, y) => {
        if (!frame || confirm.getAttribute("aria-busy") === "true") return;
        selection = { point: offsetPoint(center, x, y, zoom), exact: zoom >= 15 };
        paint();
        confirm.disabled = false;
        status.textContent = "已选点，点击「使用此位置」";
    };
    const boundedZoom = value => Math.min(17, Math.max(3, value));
    const zoomAt = (delta, x = 0, y = 0) => {
        if (!frame) return;
        const next = boundedZoom(zoom + delta);
        if (next === zoom) return;
        center = offsetPoint(offsetPoint(center, x, y, zoom), -x, -y, next);
        zoom = next;
        paint();
        scheduleFrame();
    };
    const geometry = () => {
        const [first, second] = pointers.values();
        return second
            ? { midpoint: [(first[0] + second[0]) / 2, (first[1] + second[1]) / 2],
                distance: Math.max(1, Math.hypot(first[0] - second[0], first[1] - second[1])) }
            : { midpoint: first, distance: 1 };
    };
    const startGesture = () => {
        const start = geometry();
        gesture = { ...start, zoom, anchor: offsetPoint(center, ...localPoint(start.midpoint), zoom) };
    };
    canvas.addEventListener("pointerdown", event => {
        if (!frame || event.button !== 0 || pointers.size >= 2) return;
        if (!pointers.size) moved = false;
        else moved = true;
        pointers.set(event.pointerId, [event.clientX, event.clientY]);
        startGesture();
        clearTimeout(timer);
        canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", event => {
        if (!pointers.has(event.pointerId)) return;
        pointers.set(event.pointerId, [event.clientX, event.clientY]);
        const { midpoint, distance } = geometry();
        if (!moved && Math.hypot(midpoint[0] - gesture.midpoint[0], midpoint[1] - gesture.midpoint[1]) <= 5) return;
        moved = true;
        canvas.classList.add("is-panning");
        zoom = boundedZoom(gesture.zoom + Math.log2(distance / gesture.distance));
        const [x, y] = localPoint(midpoint);
        center = offsetPoint(gesture.anchor, -x, -y, zoom);
        paint();
    });
    const endGesture = event => {
        if (!pointers.delete(event.pointerId)) return;
        if (pointers.size) {
            startGesture();
        } else {
            if (!moved && event.type === "pointerup") mark(...localPoint([event.clientX, event.clientY]));
            canvas.classList.remove("is-panning");
            scheduleFrame();
        }
    };
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) canvas.addEventListener(type, endGesture);
    canvas.addEventListener("wheel", event => {
        if (!frame) return;
        event.preventDefault();
        const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? MAP_HEIGHT : 1);
        zoomAt(Math.max(-0.7, Math.min(0.7, -delta / 240)), ...localPoint([event.clientX, event.clientY]));
    }, { passive: false });
    canvas.addEventListener("click", event => { if (!event.detail) mark(0, 0); });
    for (const button of dialog.querySelectorAll("[data-zoom]")) {
        button.addEventListener("click", () => zoomAt(Number(button.dataset.zoom)));
    }

    search.addEventListener("submit", async event => {
        event.preventDefault();
        const field = search.querySelector("input");
        const query = field.value.trim();
        if (query.length < 2) return;
        const submit = search.querySelector("button");
        searchRequest?.abort();
        const request = new AbortController();
        searchRequest = request;
        submit.disabled = true;
        matches.hidden = true;
        status.textContent = "正在搜索地点…";
        try {
            const url = placesUrl("");
            url.searchParams.set("q", query.slice(0, 80));
            const response = await fetch(url, { signal: request.signal });
            if (!response.ok) throw new Error("Search unavailable");
            const results = (await response.json()).filter(row => row.coordinates);
            if (request.signal.aborted || field.value.trim() !== query || !dialog.open) return;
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
            if (!request.signal.aborted) status.textContent = "地点搜索暂不可用，可直接在地图上选点";
        } finally {
            if (searchRequest === request) submit.disabled = false;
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
        matches.hidden = true;
        const field = search.querySelector("input");
        field.value = input.value.trim();
        dialog.showModal();
        fitVisibleViewport();
        resizeMap.observe(canvas);
        visualViewport?.addEventListener("resize", fitVisibleViewport);
        visualViewport?.addEventListener("scroll", fitVisibleViewport);
        paint();
        loadFrame();
        if (!known && field.value.length > 1) search.requestSubmit();
    });
    dialog.querySelector(".close-map").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
        clearTimeout(timer);
        frameRequest += 1;
        searchRequest?.abort();
        resizeMap.disconnect();
        visualViewport?.removeEventListener("resize", fitVisibleViewport);
        visualViewport?.removeEventListener("scroll", fitVisibleViewport);
        pointers.clear();
        canvas.classList.remove("is-panning");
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
