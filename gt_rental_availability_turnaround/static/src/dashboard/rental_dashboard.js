import { Component, onMounted, proxy, signal, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

const model = "gt.rental.analytics";
const reports = {
    utilization: "Equipment utilization", turnaround: "Turnaround performance",
    returns: "Late return performance", conflicts: "Conflict resolution",
};
const definitions = {
    utilization: [["utilization", "Gross elapsed utilization", "%"], ["actual", "Issued hours"],
        ["eligible", "Eligible fleet hours"], ["completed", "Completed returns"],
        ["overlaps", "Units with overlapping custody"], ["coverage", "Coverage"]],
    turnaround: [["rate", "Within target", "%"], ["count", "Completed tasks"], ["valid", "Valid targets"],
        ["target", "Average target", " min"], ["actual", "Average elapsed", " min"],
        ["variance", "Average variance", " min"], ["within", "On time"], ["beyond", "Beyond target"]],
    returns: [["rate", "Late returns", "%"], ["count", "Completed returns"], ["on_time", "On time"],
        ["late", "Late"], ["hours", "Total late hours"], ["average", "Average delay when late", " min"]],
    conflicts: [["resolved", "Episodes resolved"], ["detected", "Episodes detected"],
        ["average", "Average resolution", " min"], ["timed", "Verified durations"]],
};

export class RentalDashboard extends Component {
    static template = "gt_rental_availability_turnaround.Dashboard";
    props = useProps(standardActionServiceProps);
    root = signal.ref();

    setup() {
        this.orm = useService("orm");
        this.actions = useService("action");
        this.notify = useService("notification");
        this.reports = reports;
        this.dimensions = ["company", "warehouse", "category", "product", "equipment"];
        this.periods = { today: "Today", week: "Last 7 days", month: "Last 30 days",
            current: "This month", previous: "Previous month", custom: "Custom dates" };
        this.formatter = new Intl.NumberFormat(user.lang, { maximumFractionDigits: 3 });
        this.request = 0;
        this.s = proxy({
            filters: { company: user.activeCompany.id, period: "month" },
            report: this.props.action.params?.report || "", page: 0, group: "",
            ...this.props.state?.rental, data: null, loading: true, error: false,
        });
        useSetupAction({ getLocalState: () => ({ rental: this.parameters() }) });
        onMounted(() => this.load());
    }

    parameters() {
        const { filters, report, page, group } = this.s;
        return { filters: { ...filters }, report, page, group };
    }

    async load(page = this.s.page) {
        const id = ++this.request;
        this.s.page = page;
        this.s.loading = true;
        this.s.error = false;
        const p = this.parameters();
        try {
            const data = await this.orm.call(model, "dashboard", [p.filters, p.report, page, p.group]);
            if (id === this.request) {
                this.s.data = data;
                this.s.filters = data.filters;
            }
        } catch {
            if (id === this.request) {
                this.s.error = true;
            }
        } finally {
            if (id === this.request) {
                this.s.loading = false;
            }
        }
    }

    change(key, value) {
        const filters = this.s.filters;
        const index = this.dimensions.indexOf(key);
        if (index >= 0) {
            filters[key] = Number(value);
            for (const child of this.dimensions.slice(index + 1)) {
                delete filters[child];
            }
        } else {
            filters[key] = value;
        }
        if (key === "period" && value === "custom") {
            const today = this.s.data.today;
            filters.start = today;
            filters.end = today;
        }
        if (filters.period === "custom" && (!filters.start || !filters.end)) {
            this.request++;
            this.s.loading = false;
            this.s.error = true;
            return;
        }
        this.load(0);
    }

    open(report) {
        this.s.report = report;
        this.s.group = "";
        this.load(0);
        this.root()?.scrollTo(0, 0);
    }

    reset() {
        this.s.filters = { company: user.activeCompany.id, period: "month" };
        this.load(0);
    }

    groupBy(value) {
        this.s.group = value;
        this.load(0);
    }

    async drill(key, id = 0) {
        try {
            const action = await this.orm.call(model, "drill", [{ ...this.s.filters }, key, id]);
            await this.actions.doAction(action);
        } catch {
            this.notify.add("Unable to open these records. Refresh and check access.", { type: "warning" });
        }
    }

    async exportRows() {
        const p = this.parameters();
        try {
            const csv = await this.orm.call(model, "export_csv", [p.filters, p.report, p.group]);
            const link = document.createElement("a");
            link.href = URL.createObjectURL(new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" }));
            link.download = "rental-" + p.report + ".csv";
            link.click();
            setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        } catch {
            this.notify.add("Export failed. Check access and retry.", { type: "danger" });
        }
    }

    format(value, unit = "") {
        if (value === null) {
            return "N/A";
        }
        return typeof value === "number" ? this.formatter.format(value) + unit : value;
    }

    get summaries() {
        const { report, data } = this.s;
        return Object.keys(reports).filter((key) => !report || report === key).map((key) => {
            const values = report ? data.summary : data.performance[key];
            return { key, title: reports[key], values, metrics: definitions[key].map(([name, label, unit]) =>
                ({ label, text: this.format(values[name], unit) })) };
        });
    }

    get chart() {
        const { report, data } = this.s;
        const rows = (report ? data.summary : data.performance.turnaround).chart || [];
        const scale = Math.max(1, ...rows.map((r) => Math.max(r.target, r.actual)));
        return rows.map((r) => ({ ...r, actualWidth: 100*r.actual/scale, targetWidth: 100*r.target/scale }));
    }
}

registry.category("actions").add("gt_rental_availability_turnaround.dashboard", RentalDashboard);
