"""Compact source color controls; changes apply to preview, never annotation data."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout
from ui.widgets import QGroupBox, ResolvedComboBox, QLabel, QPushButton, SimpleIntEdit, configure_decoder_combo
from app.i18n import tr, join_text
from media.color import DEFAULTS, configure_color


class ColorControls(QGroupBox):
    def __init__(self, main):
        super().__init__(tr("Color"))
        self.main = main
        row = QGridLayout(self)
        row.setContentsMargins(6, 5, 6, 5)
        row.setSpacing(5)
        self.source = ResolvedComboBox()
        for label, value in (("Auto", "auto"), ("BT.601", "bt601"), ("BT.709", "bt709"),
                             ("BT.2020 SDR", "bt2020"), ("BT.2020 PQ (HDR10)", "pq"), ("BT.2020 HLG", "hlg")):
            self.source.addItem(label, value)
        self.levels = ResolvedComboBox()
        for label, value in (("Auto","auto"), ("Limited","limited"), ("Full","full")):
            self.levels.addItem(label, value)
        self.hdr = ResolvedComboBox()
        for label, value in (("Auto → SDR","auto"), ("SDR (same mapping)","sdr"), ("Off / clip","off")):
            self.hdr.addItem(label, value)
        self.hdr.setToolTip(tr("Auto keeps native GPU HDR mapping. SDR (same mapping) uses the CPU/reverse FFmpeg color filter in libmpv too, with higher CPU use. Both output SDR; ordinary SDR keeps its fast path."))
        self.peak = SimpleIntEdit()
        self.peak.setRange(0, 10000)
        self.peak.setEmptyValue(0)
        self.peak.setValue(0)
        self.peak.setToolTip(tr("HDR source peak in nits. Blank / 0 uses video metadata, falling back to 1000. HDR conversion uses a shared 203-nit reference white; preview output is SDR, including libmpv."))
        for combo in (self.source, self.levels, self.hdr):
            configure_decoder_combo(combo)
        self.apply_btn = QPushButton(tr("Apply"))
        self.apply_btn.clicked.connect(self.apply)
        self.info = QLabel()
        self.info.setWordWrap(True)
        source_label = QLabel(tr("Source:"))
        levels_label = QLabel(tr("Range:"))
        hdr_label = QLabel(tr("HDR:"))
        peak_label = QLabel(tr("Peak nits:"))
        row.addWidget(source_label, 0, 0)
        row.addWidget(self.source, 0, 1)
        row.addWidget(levels_label, 0, 2, alignment=Qt.AlignRight)
        row.addWidget(self.levels, 0, 3)
        row.addWidget(hdr_label, 1, 0)
        row.addWidget(self.hdr, 1, 1)
        row.addWidget(peak_label, 1, 2, alignment=Qt.AlignRight)
        row.addWidget(self.peak, 1, 3)
        row.addWidget(self.apply_btn, 1, 4)
        row.addWidget(self.info, 2, 0, 1, 5)
        row.setColumnStretch(1, 1)
        row.setColumnStretch(3, 1)

    def values(self):
        return {"color/source":self.source.currentData(), "color/range":self.levels.currentData(),
                "color/hdr":self.hdr.currentData(), "color/peak":self.peak.value()}

    def load(self, settings):
        for key, widget in (("source",self.source), ("range",self.levels), ("hdr",self.hdr)):
            widget.setCurrentIndex(max(0, widget.findData(str(settings.value("color/"+key, DEFAULTS[key])))))
        from core.reviewer_core import safe_int
        self.peak.setValue(safe_int(settings.value("color/peak", 0), 0))
        configure_color({key.split("/")[1]:value for key,value in self.values().items()})
        self.applied_values = self.values()
        self._info_path = None

    def apply(self):
        configure_color({key.split("/")[1]:value for key,value in self.values().items()})
        if self.values() != self.applied_values:
            self.applied_values = self.values()
            self.main.reload_preview_decoders()
        self.main.refresh_settings_dirty_state()
        self._info_path = None
        self.refresh_info()

    def refresh_info(self):
        from media.decoding import video_color_metadata, resolve_ffprobe_executable
        path = getattr(getattr(self.main, "session", None), "video_path", None)
        request = (path,self.main.decoder_ffprobe_edit.text(),self.main.decoder_ffmpeg_edit.text())
        if path is not None and request == getattr(self, "_info_path", object()):
            return
        self._info_path = request
        if path is None:
            self.info.setText(tr("Auto uses video color tags; untagged SD / HD falls back to BT.601 / BT.709."))
            self.source.setResolution("Auto", "no video")
            self.levels.setResolution("Auto", "no video")
            self.hdr.setResolution("Auto → SDR", "no video")
            return
        meta = video_color_metadata(path, resolve_ffprobe_executable(self.main.decoder_ffprobe_edit.text(), self.main.decoder_ffmpeg_edit.text()))
        if not meta:
            self.info.setText(tr("Color metadata unavailable. Check the FFprobe path."))
            for combo, label in ((self.source,"Auto"), (self.levels,"Auto"), (self.hdr,"Auto → SDR")):
                combo.setResolution(label, "unknown")
            return
        from media.color import source_color
        settings = {key.split("/")[1]:value for key,value in self.applied_values.items()}
        info = source_color(meta, settings)
        auto = source_color(meta, {**settings,"source":"auto","range":"auto"})
        source_name = {"smpte170m":"BT.601", "bt470bg":"BT.601", "bt709":"BT.709",
                       "bt2020nc":"BT.2020", "bt2020c":"BT.2020"}.get(auto["matrix"],auto["matrix"])
        if auto["hdr"]:
            source_name += " HLG" if auto["transfer"]=="arib-std-b67" else " PQ"
        self.source.setResolution("Auto", source_name)
        self.levels.setResolution("Auto", "Full" if auto["range"]=="pc" else "Limited")
        self.hdr.setResolution("Auto → SDR", "HDR → SDR" if info["hdr"] else "SDR")
        labels = ("Matrix", "Primaries", "Transfer", "Range")
        keys = ("color_space","color_primaries","color_transfer","color_range")
        fallback = (auto["matrix"],auto["primaries"],auto["transfer"],auto["range"])
        reported = [str(meta.get(key) or "") not in ("","unknown","unspecified") for key in keys]
        values = [str(meta[key]) if present else value for key,value,present in zip(keys,fallback,reported)]
        self.info.setText(tr("{v0} · {v1} · {v2} · {v3}{v4}",
            **{"v"+str(i):v for i,v in enumerate(values)},
            v4=tr(" (inferred)") if not all(reported) else ""))
        self.info.setToolTip(join_text("\n", [tr("{field}: {value} ({origin})", field=tr(label), value=value,
            origin=tr("video tag" if present else "inferred")) for label,value,present in zip(labels,values,reported)]))
