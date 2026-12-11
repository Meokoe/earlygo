export default function planRequest({ data, setTriggerValue }) {
    const { job, endpoint } = data;
    const form = document.querySelector(".st-key-trip-input");
    if (form && job) {
        form.dataset.planningLock = "";
        form.inert = true;
    } else if (form?.hasAttribute("data-planning-lock")) {
        form.removeAttribute("data-planning-lock");
        form.inert = false;
    }

    const previous = window.earlyGoPlanning;
    if (job && previous?.id === job.id) {
        previous.publish = setTriggerValue;
        return;
    }
    previous?.controller.abort();
    delete window.earlyGoPlanning;
    if (!job) return;

    const controller = new AbortController();
    const active = { id: job.id, controller, publish: setTriggerValue };
    window.earlyGoPlanning = active;
    document.querySelector(".st-key-cancel-plan button")?.focus({ preventScroll: true });
    const timeout = setTimeout(() => controller.abort("timeout"), 100_000);

    const report = result => {
        if (window.earlyGoPlanning === active) active.publish("complete", { id: job.id, ...result });
    };
    const submit = async () => {
        try {
            const reply = await fetch(endpoint, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(job.request),
                signal: controller.signal,
            });
            if (!reply.ok) throw new Error("Planning request failed");
            const plan = await reply.json();
            if (!controller.signal.aborted) report({ plan });
        } catch {
            if (!controller.signal.aborted || controller.signal.reason === "timeout") report({ plan: null });
        } finally {
            clearTimeout(timeout);
        }
    };
    submit();
}
