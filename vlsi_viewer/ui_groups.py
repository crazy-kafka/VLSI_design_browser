"""Instance Groups dock: edit instance-group conditions and their metrics."""
import re

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox, QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from . import icons, instance_groups as ig, theme


def _copy_clause(clause):
    return {k: (dict(v) if isinstance(v, dict) else v)
            for k, v in clause.items()}


class ConditionCard(QGroupBox):
    """One OR-ed condition: every attribute is shown; untouched inputs are ignored."""

    def __init__(self, on_remove=None, parent=None):
        super().__init__("Condition", parent)
        self._on_remove = on_remove
        self.text_edits = {}     # str attributes
        self.min_edits = {}      # int/float attributes
        self.max_edits = {}
        self.bool_checks = {}    # bool attributes (tri-state)

        self._collapsed = False
        root = QVBoxLayout(self)
        root.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(4)
        self.collapse_btn = QToolButton()
        self.collapse_btn.setIcon(icons.icon("chevron-down"))
        self.collapse_btn.setFixedSize(26, 26)
        self.collapse_btn.setToolTip("Collapse condition")
        self.collapse_btn.clicked.connect(
            lambda: self.set_collapsed(not self._collapsed))
        top.addWidget(self.collapse_btn)
        top.addStretch(1)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setIcon(icons.icon("close"))
        theme.set_variant(self.remove_btn, "quiet")
        self.remove_btn.clicked.connect(self._remove)
        top.addWidget(self.remove_btn)
        root.addLayout(top)

        self.body = QWidget()
        grid = QGridLayout(self.body)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnStretch(1, 1)
        current_section = None
        row = 0
        for spec in ig.GROUP_ATTRS.values():
            if spec.section != current_section:
                current_section = spec.section
                section = QLabel(spec.section)
                theme.set_role(section, "section")
                grid.addWidget(section, row, 0, 1, 2)
                row += 1
            label = QLabel(spec.name)
            grid.addWidget(label, row, 0)
            if spec.dtype == "str":
                edit = QLineEdit()
                edit.setPlaceholderText("regex (blank = any; use ^...$ for exact)")
                self.text_edits[spec.name] = edit
                grid.addWidget(edit, row, 1)
            elif spec.dtype in ("int", "float"):
                host = QWidget()
                hl = QHBoxLayout(host)
                hl.setContentsMargins(0, 0, 0, 0)
                lo = QLineEdit()
                lo.setPlaceholderText("min")
                hi = QLineEdit()
                hi.setPlaceholderText("max")
                lo.setMaximumWidth(90)
                hi.setMaximumWidth(90)
                hl.addWidget(QLabel("min"))
                hl.addWidget(lo)
                hl.addSpacing(6)
                hl.addWidget(QLabel("max"))
                hl.addWidget(hi)
                hl.addStretch(1)
                self.min_edits[spec.name] = lo
                self.max_edits[spec.name] = hi
                grid.addWidget(host, row, 1)
            else:
                chk = QCheckBox("Any")
                chk.setTristate(True)
                chk.setCheckState(Qt.PartiallyChecked)
                chk.stateChanged.connect(
                    lambda _state, name=spec.name: self._sync_bool_text(name))
                self.bool_checks[spec.name] = chk
                grid.addWidget(chk, row, 1, Qt.AlignLeft)
            row += 1
        root.addWidget(self.body)

    def set_collapsed(self, collapsed):
        """Hide/show the attribute body while keeping all entered values."""
        self._collapsed = bool(collapsed)
        self.body.setVisible(not self._collapsed)
        self.collapse_btn.setIcon(
            icons.icon("chevron-right" if self._collapsed else "chevron-down"))
        self.collapse_btn.setToolTip(
            "Expand condition" if self._collapsed else "Collapse condition")

    def is_collapsed(self):
        return self._collapsed

    def _remove(self):
        if self._on_remove is not None:
            self._on_remove(self)

    def _sync_bool_text(self, attr):
        chk = self.bool_checks[attr]
        state = chk.checkState()
        chk.setText("Any" if state == Qt.PartiallyChecked
                    else ("True" if state == Qt.Checked else "False"))

    def reset(self):
        for edit in self.text_edits.values():
            edit.clear()
        for edit in self.min_edits.values():
            edit.clear()
        for edit in self.max_edits.values():
            edit.clear()
        for name, chk in self.bool_checks.items():
            chk.setCheckState(Qt.PartiallyChecked)
            self._sync_bool_text(name)

    def set_clause(self, clause):
        self.reset()
        for attr, constraint in clause.items():
            if attr in self.text_edits:
                self.text_edits[attr].setText(constraint["regex"])
            elif attr in self.min_edits:
                if "min" in constraint:
                    self.min_edits[attr].setText(str(constraint["min"]))
                if "max" in constraint:
                    self.max_edits[attr].setText(str(constraint["max"]))
            elif attr in self.bool_checks:
                chk = self.bool_checks[attr]
                chk.setCheckState(Qt.Checked if constraint else Qt.Unchecked)
                self._sync_bool_text(attr)
            else:
                raise ValueError(f"unknown attribute {attr!r}")

    def clause(self):
        """Only touched inputs become constraints; untouched ones are omitted."""
        out = {}
        for attr, edit in self.text_edits.items():
            text = edit.text().strip()
            if not text:
                continue
            try:
                re.compile(text)
            except re.error as exc:
                raise ValueError(f"invalid regex for {attr}: {exc}") from None
            out[attr] = {"regex": text}
        specs = {name: spec for name, spec in ig.GROUP_ATTRS.items()
                 if spec.dtype in ("int", "float")}
        for attr in self.min_edits:
            spec = specs.get(attr)
            if spec is None:
                continue
            lo_t = self.min_edits[attr].text().strip()
            hi_t = self.max_edits[attr].text().strip()
            if not lo_t and not hi_t:
                continue
            vals = {}
            for bound, text in (("min", lo_t), ("max", hi_t)):
                if not text:
                    continue
                if spec.dtype == "int":
                    try:
                        vals[bound] = int(text)
                    except ValueError:
                        raise ValueError(
                            f"{bound} for {attr} must be an integer") from None
                else:
                    try:
                        vals[bound] = float(text)
                    except ValueError:
                        raise ValueError(
                            f"{bound} for {attr} must be a number") from None
            if "min" in vals and "max" in vals and vals["min"] > vals["max"]:
                raise ValueError(f"min > max for {attr}")
            out[attr] = vals
        for attr, chk in self.bool_checks.items():
            state = chk.checkState()
            if state == Qt.PartiallyChecked:
                continue
            out[attr] = (state == Qt.Checked)
        return out


class GroupPanel(QWidget):
    """Edit instance groups and the metrics computed from them.

    The panel emits the whole validated :class:`MetricConfig` on Apply, Delete
    and Load; MainWindow owns the applied definitions.
    """

    config_changed = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._config = ig.MetricConfig()
        self._editing_name = None
        self._loading = False
        self._auto_name = {compute: True for compute in ig.COMPUTES}
        self._match_counts = {}
        self._power_available = True

        root = QVBoxLayout(self)

        groups_header = QLabel("Groups")
        theme.set_role(groups_header, "section")
        root.addWidget(groups_header)
        self.group_list = QListWidget()
        self.group_list.setMaximumHeight(120)
        self.group_list.currentRowChanged.connect(self._on_group_selected)
        root.addWidget(self.group_list)

        row_btns = QHBoxLayout()
        self.new_btn = QPushButton("New group")
        self.new_btn.setIcon(icons.icon("add"))
        self.new_btn.clicked.connect(self.new_group)
        self.delete_btn = QPushButton("Delete group")
        self.delete_btn.setIcon(icons.icon("close"))
        theme.set_variant(self.delete_btn, "danger")
        self.delete_btn.clicked.connect(self.delete_group)
        row_btns.addWidget(self.new_btn)
        row_btns.addWidget(self.delete_btn)
        row_btns.addStretch(1)
        root.addLayout(row_btns)

        editor = QWidget()
        el = QVBoxLayout(editor)
        el.setContentsMargins(0, 0, 0, 0)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("Name"))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("instance group name")
        self.name_edit.textChanged.connect(self._on_name_changed)
        name_row.addWidget(self.name_edit, 1)
        el.addLayout(name_row)

        hint = QLabel(
            "Match ANY condition (OR). Inside a condition, filled attributes are "
            "ANDed; blank / Any attributes are ignored.")
        hint.setWordWrap(True)
        el.addWidget(hint)
        self.match_label = QLabel("Matches: apply to count")
        theme.set_role(self.match_label, "status")
        el.addWidget(self.match_label)

        self._conditions_host = QWidget()
        self._conditions_layout = QVBoxLayout(self._conditions_host)
        self._conditions_layout.setContentsMargins(0, 0, 0, 0)
        el.addWidget(self._conditions_host)
        self.condition_cards = []

        self.add_condition_btn = QPushButton("Add condition (OR)")
        self.add_condition_btn.setIcon(icons.icon("add"))
        self.add_condition_btn.clicked.connect(lambda: self.add_condition())
        el.addWidget(self.add_condition_btn)

        el.addWidget(QLabel("Computations for this group (check any; names editable):"))
        comp_box = QFrame()
        comp_grid = QGridLayout(comp_box)
        comp_grid.setContentsMargins(0, 0, 0, 0)
        self.compute_checks = {}
        self.compute_names = {}
        for row, (compute, spec) in enumerate(ig.COMPUTES.items()):
            chk = QCheckBox(f"{compute} — {spec.label}")
            chk.stateChanged.connect(
                lambda state, c=compute: self._on_compute_toggled(c, state))
            name = QLineEdit()
            name.setPlaceholderText("metric name")
            name.setEnabled(False)
            name.textEdited.connect(
                lambda _text, c=compute: self._auto_name.__setitem__(c, False))
            self.compute_checks[compute] = chk
            self.compute_names[compute] = name
            comp_grid.addWidget(chk, row, 0)
            comp_grid.addWidget(name, row, 1)
        comp_grid.setColumnStretch(1, 1)
        el.addWidget(comp_box)

        self.error_label = QLabel("")
        self.error_label.setWordWrap(True)
        theme.set_role(self.error_label, "error")
        el.addWidget(self.error_label)

        actions = QHBoxLayout()
        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setIcon(icons.icon("check"))
        theme.set_variant(self.apply_btn, "primary")
        self.apply_btn.clicked.connect(self.apply)
        self.revert_btn = QPushButton("Revert")
        theme.set_variant(self.revert_btn, "quiet")
        self.revert_btn.clicked.connect(self.revert)
        actions.addWidget(self.apply_btn)
        actions.addWidget(self.revert_btn)
        actions.addStretch(1)
        el.addLayout(actions)
        el.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(editor)
        root.addWidget(scroll, 1)

        io = QHBoxLayout()
        self.load_btn = QPushButton("Load JSON…")
        self.load_btn.setIcon(icons.icon("load"))
        self.load_btn.clicked.connect(self._on_load)
        self.dump_btn = QPushButton("Dump JSON…")
        self.dump_btn.setIcon(icons.icon("dump"))
        self.dump_btn.clicked.connect(self._on_dump)
        io.addWidget(self.load_btn)
        io.addStretch(1)
        io.addWidget(self.dump_btn)
        root.addLayout(io)

        self.set_config(self._config)

    # -- public state ------------------------------------------------------
    def config(self) -> ig.MetricConfig:
        return self._config

    def set_config(self, config: ig.MetricConfig):
        """Install applied definitions without emitting."""
        self._config = config
        self._match_counts = {}
        self._refresh_list()
        if config.instance_groups:
            self._load_group(config.instance_groups[0])
        else:
            self._load_blank()

    def set_match_counts(self, counts):
        """Show matched-instance counts without reloading the editor."""
        self._match_counts = {name: int(value)
                              for name, value in (counts or {}).items()}
        for i in range(self.group_list.count()):
            item = self.group_list.item(i)
            item.setText(self._group_row_text(item.data(Qt.UserRole)))
        self._update_match_label()

    def _update_match_label(self):
        if self._editing_name is None:
            self.match_label.setText("Matches: apply to count")
            return
        count = self._match_counts.get(self._editing_name)
        self.match_label.setText(
            "Matches: —" if count is None
            else f"Matches: {count:,} instances")

    def set_power_available(self, available: bool):
        """Enable power-dependent computations only when the design carries power data."""
        self._power_available = bool(available)
        for compute, chk in self.compute_checks.items():
            if not ig.COMPUTES[compute].needs_power:
                continue
            chk.setEnabled(self._power_available)
            chk.setToolTip("" if self._power_available
                           else "No power data in this design")

    def _check_power_allowed(self, metrics):
        if self._power_available:
            return
        blocked = [m.name for m in metrics
                   if ig.COMPUTES[m.compute].needs_power]
        if blocked:
            raise ValueError(
                "power data is not provided; power metric(s) cannot be used: "
                + ", ".join(blocked))

    # -- editor population -------------------------------------------------
    def _clear_conditions(self):
        for card in self.condition_cards:
            self._conditions_layout.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self.condition_cards = []

    def _renumber_conditions(self):
        for i, card in enumerate(self.condition_cards, start=1):
            card.setTitle(f"Condition {i}")

    def add_condition(self, clause=None):
        card = ConditionCard(on_remove=self._remove_condition)
        self._conditions_layout.addWidget(card)
        self.condition_cards.append(card)
        if clause:
            card.set_clause(clause)
        self._renumber_conditions()
        return card

    def _remove_condition(self, card):
        if card not in self.condition_cards:
            return
        self.condition_cards.remove(card)
        self._conditions_layout.removeWidget(card)
        card.setParent(None)
        card.deleteLater()
        self._renumber_conditions()

    def _load_blank(self):
        self._loading = True
        try:
            self._editing_name = None
            self.name_edit.clear()
            self._clear_conditions()
            self.add_condition()
            for compute in ig.COMPUTES:
                self.compute_checks[compute].setChecked(False)
                self.compute_names[compute].clear()
                self.compute_names[compute].setEnabled(False)
                self._auto_name[compute] = True
            self.error_label.clear()
        finally:
            self._loading = False
        self._update_match_label()

    def _load_group(self, group):
        self._loading = True
        try:
            self._editing_name = group.name
            self.name_edit.setText(group.name)
            self._clear_conditions()
            for clause in group.match:
                self.add_condition(clause)
            if not self.condition_cards:
                self.add_condition()
            metrics = {m.compute: m
                       for m in self._config.metrics_for_group(group.name)}
            for compute in ig.COMPUTES:
                metric = metrics.get(compute)
                chk = self.compute_checks[compute]
                name = self.compute_names[compute]
                if metric is not None:
                    chk.setChecked(True)
                    name.setEnabled(True)
                    name.setText(metric.name)
                    self._auto_name[compute] = (
                        metric.name == ig.default_metric_name(group.name, compute))
                else:
                    chk.setChecked(False)
                    name.setEnabled(False)
                    name.clear()
                    self._auto_name[compute] = True
            self.error_label.clear()
        finally:
            self._loading = False
        self._update_match_label()
        self._select_list_row(group.name)

    def _select_list_row(self, name):
        self.group_list.blockSignals(True)
        try:
            row = -1
            for i in range(self.group_list.count()):
                if self.group_list.item(i).data(Qt.UserRole) == name:
                    row = i
                    break
            self.group_list.setCurrentRow(row)
        finally:
            self.group_list.blockSignals(False)

    def _group_row_text(self, name):
        group = self._config.group(name)
        if group is None:
            return name
        conds = len(group.match)
        n_metrics = len(self._config.metrics_for_group(name))
        label = (f"{name}    {conds} condition"
                 f"{'' if conds == 1 else 's'} · {n_metrics} metric"
                 f"{'' if n_metrics == 1 else 's'}")
        count = self._match_counts.get(name)
        if count is not None:
            label += f" · {count:,} matched"
        return label

    def _refresh_list(self, select_name=None):
        self.group_list.blockSignals(True)
        try:
            self.group_list.clear()
            for group in self._config.instance_groups:
                item = QListWidgetItem(self._group_row_text(group.name))
                item.setData(Qt.UserRole, group.name)
                self.group_list.addItem(item)
            if select_name is not None:
                for i in range(self.group_list.count()):
                    if self.group_list.item(i).data(Qt.UserRole) == select_name:
                        self.group_list.setCurrentRow(i)
                        break
        finally:
            self.group_list.blockSignals(False)

    # -- signals -----------------------------------------------------------
    def _on_group_selected(self, row):
        if self._loading or row < 0:
            return
        if 0 <= row < len(self._config.instance_groups):
            self._load_group(self._config.instance_groups[row])

    def _on_name_changed(self, text):
        if self._loading:
            return
        gname = text.strip()
        for compute, chk in self.compute_checks.items():
            if not chk.isChecked() or not self._auto_name.get(compute, False):
                continue
            self.compute_names[compute].setText(
                ig.default_metric_name(gname, compute) if gname else "")

    def _on_compute_toggled(self, compute, state):
        if self._loading:
            return
        checked = bool(state)
        name_edit = self.compute_names[compute]
        name_edit.setEnabled(checked)
        if not checked:
            return
        if not name_edit.text().strip():
            gname = self.name_edit.text().strip()
            name_edit.setText(ig.default_metric_name(gname, compute) if gname
                              else compute)
            self._auto_name[compute] = True

    # -- actions -----------------------------------------------------------
    def new_group(self):
        self.group_list.blockSignals(True)
        self.group_list.setCurrentRow(-1)
        self.group_list.blockSignals(False)
        self._load_blank()

    def revert(self):
        if self._editing_name is not None:
            group = self._config.group(self._editing_name)
            if group is not None:
                self._load_group(group)
                return
        self._load_blank()

    def delete_group(self):
        if self._editing_name is None:
            return False
        name = self._editing_name
        groups = tuple(g for g in self._config.instance_groups if g.name != name)
        metrics = tuple(m for m in self._config.metrics
                        if m.instance_group != name)
        cfg = ig.MetricConfig(groups, metrics)
        self._config = cfg
        self._match_counts = {}
        self._refresh_list()
        if groups:
            self._load_group(groups[0])
        else:
            self._load_blank()
        self.config_changed.emit(cfg)
        return True

    def _metric_dict(self, metric):
        return {
            "name": metric.name,
            "metric_group": metric.metric_group,
            "instance_group": metric.instance_group,
            "compute": metric.compute,
        }

    def _build_applied_config(self):
        name = self.name_edit.text().strip()
        if not name:
            raise ValueError("group name is required")
        if not self.condition_cards:
            raise ValueError("at least one condition is required")
        clauses = []
        for i, card in enumerate(self.condition_cards, start=1):
            try:
                clause = card.clause()
            except ValueError as exc:
                raise ValueError(f"condition {i}: {exc}") from None
            if not clause:
                raise ValueError(
                    f"condition {i} has no filled attribute (untouched fields are ignored)")
            clauses.append(clause)

        new_metrics = []
        for compute in ig.COMPUTES:
            if not self.compute_checks[compute].isChecked():
                continue
            mname = self.compute_names[compute].text().strip()
            if not mname:
                if self._auto_name.get(compute):
                    mname = ig.default_metric_name(name, compute)
                if not mname:
                    raise ValueError(f"metric name for {compute} is required")
            new_metrics.append({
                "name": mname, "metric_group": "custom",
                "instance_group": name, "compute": compute,
            })
        if not new_metrics:
            raise ValueError("select at least one computation")
        if not self._power_available:
            blocked = [m["name"] for m in new_metrics
                       if ig.COMPUTES[m["compute"]].needs_power]
            if blocked:
                raise ValueError(
                    "power data is not provided; power metric(s) cannot be used: "
                    + ", ".join(blocked))

        group_dicts = [{"name": g.name,
                        "match": [_copy_clause(c) for c in g.match]}
                       for g in self._config.instance_groups]
        editing = self._editing_name
        renamed = editing is not None and editing != name
        if renamed and any(g["name"].casefold() == name.casefold()
                           for g in group_dicts if g["name"] != editing):
            raise ValueError(f"duplicate instance group name {name!r}")
        current = {"name": name, "match": clauses}
        if editing is None:
            if any(g["name"].casefold() == name.casefold() for g in group_dicts):
                raise ValueError(f"duplicate instance group name {name!r}")
            group_dicts.append(current)
        else:
            idx = next((i for i, g in enumerate(group_dicts)
                        if g["name"] == editing), None)
            if idx is None:
                group_dicts.append(current)
            else:
                group_dicts[idx] = current

        old_metrics = list(self._config.metrics)
        metric_dicts = []
        for g in group_dicts:
            gname = g["name"]
            if gname == name:
                metric_dicts.extend(new_metrics)
            else:
                metric_dicts.extend(self._metric_dict(m)
                                    for m in old_metrics
                                    if m.instance_group == gname)
        return ig.parse_metric_config(
            {"metrics": metric_dicts, "instance_group": group_dicts}, user=True)

    def apply(self):
        try:
            cfg = self._build_applied_config()
        except ValueError as exc:
            self.error_label.setText(str(exc))
            return False
        self._config = cfg
        self._match_counts = {}
        self.error_label.clear()
        self._refresh_list(select_name=self.name_edit.text().strip())
        self._load_group(cfg.group(self.name_edit.text().strip()))
        self.config_changed.emit(cfg)
        return True

    # -- config files ------------------------------------------------------
    def load_from(self, path):
        cfg = ig.load_metric_config(path)
        self._check_power_allowed(cfg.metrics)
        self._config = cfg
        self._match_counts = {}
        self._refresh_list()
        if cfg.instance_groups:
            self._load_group(cfg.instance_groups[0])
        else:
            self._load_blank()
        self.config_changed.emit(cfg)
        return cfg

    def dump_to(self, path):
        ig.write_metric_config(path, self._config)

    def _on_load(self):
        path, _filter = QFileDialog.getOpenFileName(
            self, "Load instance group config", "", "JSON (*.json)")
        if not path:
            return
        if self._config.metrics or self._config.instance_groups:
            answer = QMessageBox.question(
                self, "Load instance group config",
                "Replace all current custom groups and metrics?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        try:
            self.load_from(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Load instance group config", str(exc))

    def _on_dump(self):
        path, _filter = QFileDialog.getSaveFileName(
            self, "Dump instance group config", "instance_groups.json",
            "JSON (*.json)")
        if not path:
            return
        try:
            self.dump_to(path)
        except OSError as exc:
            QMessageBox.warning(self, "Dump instance group config", str(exc))
