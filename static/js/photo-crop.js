// Square photo picker: drag & drop / browse, pan (drag) and zoom, crop box in natural pixels.
// The server re-encodes and crops (see app/core/images.py); this only computes the box.
document.addEventListener("alpine:init", function () {
  // keptUrl: a preview of the photo kept from a submit that came back with errors (the
  // form sends its token again until it is dropped or another photo is chosen).
  // removed: the current photo was marked for removal before the form came back.
  window.Alpine.data("photoCrop", function (initialUrl, keptUrl, removed) {
    return {
      url: removed ? null : keptUrl || initialUrl || null,
      kept: !!keptUrl && !removed,
      isNew: false,
      removed: !!removed,
      dragging: false,
      natW: 0,
      natH: 0,
      box: 0,
      zoom: 1,
      ox: 0,
      oy: 0,
      cropX: "",
      cropY: "",
      cropSize: "",
      _pan: null,

      init: function () {
        var self = this;
        var vp = this.$refs.viewport;
        this.box = vp.clientWidth;
        if (window.ResizeObserver) {
          new ResizeObserver(function () {
            var old = self.box;
            self.box = vp.clientWidth;
            if (old && self.box) {
              self.ox *= self.box / old;
              self.oy *= self.box / old;
            }
            self.clamp();
          }).observe(vp);
        }
      },

      get scale() {
        if (!this.natW || !this.natH || !this.box) return 1;
        return (this.box / Math.min(this.natW, this.natH)) * this.zoom;
      },

      imgStyle: function () {
        return {
          width: this.natW * this.scale + "px",
          height: this.natH * this.scale + "px",
          transform: "translate(" + this.ox + "px," + this.oy + "px)",
        };
      },

      browse: function () { this.$refs.file.click(); },

      pick: function (files) {
        if (!files || !files.length) return;
        var f = files[0];
        if (!/^image\//.test(f.type)) {
          this.$refs.file.value = "";
          this.$dispatch("app:toast", { level: "error", message: this.$el.dataset.badType });
          return;
        }
        if (this.isNew && this.url) URL.revokeObjectURL(this.url);
        this.url = URL.createObjectURL(f);
        this.isNew = true;
        this.removed = false;
      },

      drop: function (e) {
        this.dragging = false;
        var dt = e.dataTransfer;
        if (!dt || !dt.files || !dt.files.length) return;
        try { this.$refs.file.files = dt.files; } catch (err) { return; }
        this.pick(dt.files);
      },

      loaded: function (e) {
        this.natW = e.target.naturalWidth;
        this.natH = e.target.naturalHeight;
        this.zoom = 1;
        this.box = this.$refs.viewport.clientWidth;
        this.ox = (this.box - this.natW * this.scale) / 2;
        this.oy = (this.box - this.natH * this.scale) / 2;
        this.update();
      },

      setZoom: function (z) {
        var cx = this.box / 2, cy = this.box / 2;
        var old = this.scale;
        this.zoom = Math.min(4, Math.max(1, z));
        var k = this.scale / old;
        this.ox = cx - (cx - this.ox) * k;
        this.oy = cy - (cy - this.oy) * k;
        this.clamp();
      },

      wheel: function (e) {
        if (!this.isNew) return;
        e.preventDefault();
        this.setZoom(this.zoom * (e.deltaY < 0 ? 1.08 : 1 / 1.08));
      },

      down: function (e) {
        if (!this.isNew) return;
        this._pan = { x: e.clientX, y: e.clientY, ox: this.ox, oy: this.oy };
        e.target.setPointerCapture && e.target.setPointerCapture(e.pointerId);
      },
      move: function (e) {
        if (!this._pan) return;
        this.ox = this._pan.ox + (e.clientX - this._pan.x);
        this.oy = this._pan.oy + (e.clientY - this._pan.y);
        this.clamp();
      },
      up: function () { this._pan = null; },

      key: function (e) {
        if (!this.isNew) return;
        var step = e.shiftKey ? 20 : 5;
        var map = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
        if (map[e.key]) {
          e.preventDefault();
          this.ox += map[e.key][0];
          this.oy += map[e.key][1];
          this.clamp();
        } else if (e.key === "+" || e.key === "=") {
          e.preventDefault(); this.setZoom(this.zoom * 1.1);
        } else if (e.key === "-") {
          e.preventDefault(); this.setZoom(this.zoom / 1.1);
        }
      },

      clamp: function () {
        var w = this.natW * this.scale, h = this.natH * this.scale;
        this.ox = Math.min(0, Math.max(this.box - w, this.ox));
        this.oy = Math.min(0, Math.max(this.box - h, this.oy));
        this.update();
      },

      update: function () {
        if (!this.isNew || !this.natW) {
          this.cropX = this.cropY = this.cropSize = "";
          return;
        }
        var s = this.scale;
        var size = Math.round(this.box / s);
        this.cropSize = Math.min(size, this.natW, this.natH);
        this.cropX = Math.max(0, Math.min(this.natW - this.cropSize, Math.round(-this.ox / s)));
        this.cropY = Math.max(0, Math.min(this.natH - this.cropSize, Math.round(-this.oy / s)));
      },

      clear: function () {
        if (this.isNew && this.url) URL.revokeObjectURL(this.url);
        this.$refs.file.value = "";
        this.isNew = false;
        this.url = (this.kept && keptUrl) || initialUrl || null;
        this.removed = false;
        this.update();
      },

      dropKept: function () {
        this.kept = false;
        this.clear();
      },

      remove: function () {
        this.kept = false;
        this.clear();
        this.url = null;
        this.removed = true;
      },
    };
  });

  // Emergency contact becomes mandatory while the birth date makes the athlete a minor.
  window.Alpine.data("minorRule", function (birth, cutoff) {
    return {
      birth: birth || "",
      cutoff: cutoff,
      get minor() { return !!this.birth && this.birth > this.cutoff; },
    };
  });
});
