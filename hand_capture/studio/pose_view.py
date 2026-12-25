"""Optional URDF renderer: no mesh imports or rendering process until enabled."""

import math
import multiprocessing as mp
import queue
import threading
import tkinter as tk
from tkinter import ttk
from functools import lru_cache
from PIL import Image
from .tk_photo import photo_image


def contact_links(mask):
    """Map a motor-axis mask to the visible links around those joints."""
    links = ("index", "middle", "ring", "pinky")
    selected = {
        f"{name}_L{segment}"
        for i, name in enumerate(links)
        if mask & (1 << i)
        for segment in (1, 2)
    }
    if mask & 0x10:
        selected.add("thumb_L2")
    if mask & 0x20:
        selected.add("thumb_L1")
    return selected


class GpuRasterizer:
    """Small EGL/OpenGL renderer used only by the optional child process."""

    def __init__(self):
        import moderngl

        self.gl = moderngl
        self.context = moderngl.create_standalone_context(require=330, backend="egl")
        self.program = self.context.program(
            vertex_shader="""
                #version 330
                in vec3 in_position;
                in vec3 in_normal;
                in float in_link;
                in vec3 in_color;
                in float in_arrow;
                layout(std140) uniform ModelMatrices { mat4 models[16]; };
                uniform mat4 u_view;
                uniform vec2 u_xy_scale;
                uniform float u_depth_scale;
                uniform int u_contact_links;
                out vec3 color;
                out vec3 normal_view;
                out float arrow;
                void main() {
                    int link = int(in_link);
                    vec4 world = link >= 0 ? models[link] * vec4(in_position, 1.0)
                                           : vec4(in_position, 1.0);
                    vec3 normal = link >= 0 ? mat3(models[link]) * in_normal : in_normal;
                    vec4 view = u_view * world;
                    gl_Position = vec4(view.x * u_xy_scale.x,
                                       view.y * u_xy_scale.y,
                                       -view.z * u_depth_scale, 1.0);
                    color = link >= 0 && (u_contact_links & (1 << max(0, link))) != 0
                            ? vec3(1.0, 0.23, 0.27) : in_color;
                    normal_view = mat3(u_view) * normal;
                    arrow = in_arrow;
                }
            """,
            fragment_shader="""
                #version 330
                in vec3 color;
                in vec3 normal_view;
                in float arrow;
                uniform vec3 u_light;
                out vec4 frag_color;
                void main() {
                    if (arrow > 0.5) {
                        frag_color = vec4(color, 1.0);
                    } else {
                        float shade = clamp(0.35 + 0.58 *
                                            abs(dot(normalize(normal_view), u_light)),
                                            0.25, 0.95);
                        frag_color = vec4(color * shade, 1.0);
                    }
                }
            """,
        )
        self.renderer = self.context.info.get("GL_RENDERER", "OpenGL device")
        self.software = any(
            word in self.renderer.lower()
            for word in (
                "llvmpipe",
                "softpipe",
                "swrast",
                "swiftshader",
                "software rasterizer",
            )
        )
        self.framebuffer = None
        self.framebuffer_color = None
        self.framebuffer_depth = None
        self.framebuffer_size = None
        self.context.enable(self.gl.DEPTH_TEST)
        self.context.disable(self.gl.CULL_FACE)
        self.models = {}
        self.matrix_buffer = self.context.buffer(reserve=16 * 4 * 4 * 4)
        self.program["ModelMatrices"].binding = 0
        self.matrix_buffer.bind_to_uniform_block(0)

    def release(self):
        for model in self.models.values():
            model["vao"].release()
            model["buffer"].release()
            if model["arrow_vao"] is not None:
                model["arrow_vao"].release()
                model["arrow_buffer"].release()
        self.models.clear()
        if self.framebuffer is not None:
            self.framebuffer.release()
            self.framebuffer_color.release()
            self.framebuffer_depth.release()
            self.framebuffer = None
            self.framebuffer_color = None
            self.framebuffer_depth = None
            self.framebuffer_size = None
        self.matrix_buffer.release()
        self.program.release()
        self.context.release()

    def prepare_model(self, name, hand):
        import numpy as np

        if name in self.models:
            return self.models[name]
        link_names = tuple(dict.fromkeys(link for link, _ in hand.meshes))
        link_indices = {link: index for index, link in enumerate(link_names)}
        chunks = []
        for link, triangles in hand.meshes:
            normals = np.cross(
                triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
            )
            normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
            count = triangles.shape[0] * 3
            vertices = np.empty((count, 11), dtype=np.float32)
            vertices[:, :3] = triangles.reshape(-1, 3)
            vertices[:, 3:6] = np.repeat(normals, 3, axis=0)
            vertices[:, 6] = link_indices[link]
            vertices[:, 7:10] = (0.86, 0.94, 1.0)
            vertices[:, 10] = 0.0
            chunks.append(vertices)
        vertices = np.concatenate(chunks)
        buffer = self.context.buffer(vertices.tobytes())
        vao = self.context.vertex_array(
            self.program,
            [
                (
                    buffer,
                    "3f 3f 1f 3f 1f",
                    "in_position",
                    "in_normal",
                    "in_link",
                    "in_color",
                    "in_arrow",
                )
            ],
        )
        model = dict(
            link_names=link_names,
            link_indices=link_indices,
            buffer=buffer,
            vao=vao,
            vertex_count=len(vertices),
            arrow_buffer=None,
            arrow_vao=None,
            arrow_capacity=0,
            arrow_count=0,
        )
        self.models[name] = model
        return model

    def render_hand(
        self,
        name,
        hand,
        pose,
        basis,
        center,
        scale,
        radius,
        size,
        force_raw=None,
        contact_mask=0,
        *,
        markers=None,
    ):
        import numpy as np

        width, height = size
        model = self.prepare_model(name, hand)
        fk = hand.fk(pose)
        matrices = np.tile(np.eye(4, dtype=np.float32), (16, 1, 1))
        for link, index in model["link_indices"].items():
            matrices[index] = fk[link].astype(np.float32)
        self.matrix_buffer.write(matrices.transpose(0, 2, 1).copy().tobytes())
        view = np.eye(4, dtype=np.float32)
        view[:3, :3] = basis
        view[:3, 3] = -basis @ center
        self.program["u_view"].write(view.T.copy().tobytes())
        self.program["u_xy_scale"].value = (2 * scale / width, 2 * scale / height)
        self.program["u_depth_scale"].value = 1 / radius
        self.program["u_contact_links"].value = sum(
            1 << model["link_indices"][link]
            for link in contact_links(contact_mask)
            if link in model["link_indices"]
        )
        camera_light = basis @ (basis[2] * 0.7 + basis[1] * 0.5 - basis[0] * 0.3)
        camera_light /= np.linalg.norm(camera_light)
        self.program["u_light"].value = tuple(float(v) for v in camera_light)
        if self.framebuffer_size != size:
            if self.framebuffer is not None:
                self.framebuffer.release()
            if self.framebuffer_color is not None:
                self.framebuffer_color.release()
            if self.framebuffer_depth is not None:
                self.framebuffer_depth.release()
            self.framebuffer_color = self.context.texture(
                size, components=4, dtype="f1"
            )
            self.framebuffer_depth = self.context.depth_renderbuffer(size)
            self.framebuffer = self.context.framebuffer(
                color_attachments=[self.framebuffer_color],
                depth_attachment=self.framebuffer_depth,
            )
            self.framebuffer_size = size
        framebuffer = self.framebuffer
        framebuffer.use()
        self.context.viewport = (0, 0, width, height)
        framebuffer.clear(18 / 255, 30 / 255, 48 / 255, 1.0, depth=1.0)
        model["vao"].render(mode=self.gl.TRIANGLES, vertices=model["vertex_count"])
        model["arrow_count"] = 0
        if force_raw is not None:
            from .ros_markers import arrow_mesh

            arrows, colors = (
                markers if markers is not None else arrow_mesh(name, fk, force_raw)
            )
            if len(arrows):
                normals = np.cross(
                    arrows[:, 1] - arrows[:, 0], arrows[:, 2] - arrows[:, 0]
                )
                normals /= np.maximum(
                    np.linalg.norm(normals, axis=1, keepdims=True), 1e-12
                )
                count = len(arrows) * 3
                vertices = np.empty((count, 11), dtype=np.float32)
                vertices[:, :3] = arrows.reshape(-1, 3)
                vertices[:, 3:6] = np.repeat(normals, 3, axis=0)
                vertices[:, 6] = -1.0
                vertices[:, 7:10] = np.repeat(
                    np.asarray(colors, dtype=np.float32) / 255, 3, axis=0
                )
                vertices[:, 10] = 1.0
                payload = vertices.tobytes()
                if (
                    model["arrow_buffer"] is None
                    or len(payload) > model["arrow_capacity"]
                ):
                    if model["arrow_vao"] is not None:
                        model["arrow_vao"].release()
                        model["arrow_buffer"].release()
                    model["arrow_capacity"] = max(len(payload), 128 * 1024)
                    model["arrow_buffer"] = self.context.buffer(
                        reserve=model["arrow_capacity"], dynamic=True
                    )
                    model["arrow_vao"] = self.context.vertex_array(
                        self.program,
                        [
                            (
                                model["arrow_buffer"],
                                "3f 3f 1f 3f 1f",
                                "in_position",
                                "in_normal",
                                "in_link",
                                "in_color",
                                "in_arrow",
                            )
                        ],
                    )
                model["arrow_buffer"].write(payload)
                model["arrow_count"] = count
                model["arrow_vao"].render(mode=self.gl.TRIANGLES, vertices=count)
        pixels = framebuffer.read(components=3, alignment=1)
        image = Image.frombytes("RGB", size, pixels).transpose(
            Image.Transpose.FLIP_TOP_BOTTOM
        )
        return image


@lru_cache(maxsize=4)
def model_bounds(model):
    from .urdf_model import load_model
    import numpy as np

    mesh = load_model(model).posed_mesh([0.0] * 6).reshape(-1, 3)
    lo = mesh.min(axis=0)
    hi = mesh.max(axis=0)
    return (lo + hi) / 2, np.linalg.norm(hi - lo) / 2


ARROW_SCENE_MARGIN_M = 0.106  # 105 mm max arrow plus its 1.65 mm radial head.


@lru_cache(maxsize=8)
def camera_bounds(model, arrows_enabled=False):
    """Cached, orbit-stable sphere for the open hand and optional force arrows."""
    center, radius = model_bounds(model)
    return center, radius + (ARROW_SCENE_MARGIN_M if arrows_enabled else 0.0)


@lru_cache(maxsize=4)
def link_boxes(model):
    from itertools import product
    import numpy as np
    from .urdf_model import load_model

    boxes = []
    for name, triangles in load_model(model).meshes:
        mesh = triangles.reshape(-1, 3)
        corners = np.array(list(product(*zip(mesh.min(axis=0), mesh.max(axis=0)))))
        boxes.append((name, corners))
    return boxes


def posed_corners(model, fk):
    import numpy as np

    return np.concatenate(
        [
            corners @ fk[name][:3, :3].T + fk[name][:3, 3]
            for name, corners in link_boxes(model)
        ]
    )


@lru_cache(maxsize=4)
def open_corners(model):
    from .urdf_model import load_model

    return posed_corners(model, load_model(model).fk([0.0] * 6))


def render_pose(
    model,
    pose,
    yaw,
    elevation,
    zoom,
    size,
    force_raw=None,
    contact_mask=0,
    normalized=False,
    *,
    gpu=None,
):
    import numpy as np
    from PIL import ImageDraw
    from .urdf_model import load_model

    hand = load_model(model)
    camera = np.array(
        [
            math.sin(yaw) * math.cos(elevation),
            math.cos(yaw) * math.cos(elevation),
            math.sin(elevation),
        ]
    )
    right = np.cross(-camera, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    up = np.cross(camera, right)
    basis = np.stack((right, up, camera))
    center, radius = camera_bounds(model, force_raw is not None)
    w, h = size
    scale = min(w, h) * 0.88 / (2 * radius) * zoom
    markers = None
    if normalized and force_raw is not None:
        from .ros_markers import arrow_mesh

        markers = arrow_mesh(model, hand.fk(pose), force_raw, normalized=True)
    if force_raw is None or normalized:
        # The open reference keeps the camera steady as fingers curl. Include
        # the posed links so an opposed thumb also fits when viewed edge-on.
        bounds = [open_corners(model), posed_corners(model, hand.fk(pose))]
        if markers is not None:
            bounds.append(markers[0].reshape(-1, 3))
        points = np.vstack(bounds) @ basis[:2].T
        lo, hi = points.min(axis=0), points.max(axis=0)
        center = center + basis[:2].T @ ((lo + hi) / 2 - basis[:2] @ center)
        scale = 0.90 * min(w / (hi[0] - lo[0]), h / (hi[1] - lo[1])) * zoom
    if gpu is not None:
        return gpu.render_hand(
            model,
            hand,
            pose,
            basis,
            center,
            scale,
            radius,
            size,
            force_raw,
            contact_mask,
            markers=markers,
        )
    tri = hand.posed_mesh(pose)
    mesh_count = len(tri)
    selected = contact_links(contact_mask)
    highlighted = (
        np.repeat(
            [link in selected for link, _ in hand.meshes],
            [len(points) for _, points in hand.meshes],
        )
        if selected
        else None
    )
    arrow_colors = []
    if force_raw is not None:
        from .ros_markers import arrow_mesh

        arrows, arrow_colors = (
            markers
            if markers is not None
            else arrow_mesh(model, hand.fk(pose), force_raw)
        )
        tri = np.concatenate((tri, arrows))
    p = (tri - center) @ basis.T
    xy = p[:, :, :2] * [scale, -scale] + [w / 2, h / 2]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
    light = camera * 0.7 + up * 0.5 - right * 0.3
    light /= np.linalg.norm(light)
    shades = np.clip(0.35 + 0.58 * np.abs(normals @ light), 0.25, 0.95)
    image = Image.new("RGB", (w, h), "#121e30")
    draw = ImageDraw.Draw(image)
    for i in np.argsort(p[:, :, 2].mean(axis=1)):
        shade = int(shades[i] * 235)
        if i >= mesh_count:
            color = arrow_colors[i - mesh_count]
        elif highlighted is not None and highlighted[i]:
            color = (shade, int(shade * 0.23), int(shade * 0.27))
        else:
            color = (int(shade * 0.86), int(shade * 0.94), shade)
        draw.polygon([tuple(v) for v in xy[i]], fill=color)
    return image


def renderer_process(requests, results):
    # Limit BLAS oversubscription before NumPy/mesh loading in this process.
    import os
    import time

    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[key] = "1"
    gpu = None
    try:
        if os.environ.get("ABILITY_HAND_FORCE_CPU_RENDERER") != "1":
            gpu = GpuRasterizer()
    except Exception:
        backend = "CPU · OpenGL unavailable"
    else:
        if gpu is None:
            backend = "CPU · forced fallback"
        elif gpu.software:
            backend = "CPU · software OpenGL detected"
            gpu.release()
            gpu = None
        else:
            backend = "GPU · " + gpu.renderer
    while True:
        request = requests.get()
        if request is None:
            if gpu is not None:
                gpu.release()
            return
        generation, sequence, signature = request
        render_started = time.perf_counter()
        try:
            result = render_pose(*signature, gpu=gpu)
        except Exception as error:
            if gpu is None:
                result = str(error)
            else:
                gpu.release()
                gpu = None
                backend = "CPU · GPU render failed, using software renderer"
                try:
                    result = render_pose(*signature)
                except Exception as fallback_error:
                    result = str(fallback_error)
        if isinstance(result, Image.Image):
            result.info["renderer_backend"] = backend
            result.info["render_ms"] = (time.perf_counter() - render_started) * 1000
        # The parent has a dedicated receiver. Deliver the final static frame
        # even when the previous image is still being transported.
        results.send((generation, sequence, signature, result))


class PoseView(ttk.Frame):
    def __init__(self, parent, fonts, model="right_small", *, external_toggle=False):
        super().__init__(parent)
        self.fonts = fonts
        self.model = model
        self.pose = None
        self.yaw = 0.22
        self.elevation = 0.15
        self.zoom = 1.0
        self.last_signature = None
        self.desired = None
        self.photo = None
        self.alive = True
        self.drag = None
        self.process = None
        self.requests = None
        self.results = None
        self.last_render = 0
        self.enabled = tk.BooleanVar(value=False)
        self.arrows = tk.BooleanVar(value=False)
        self.force_raw = None
        row = ttk.Frame(self)
        row.pack(fill="x", padx=10, pady=6)
        ttk.Style(self).configure("Pose.TButton", font=fonts["small"], padding=(7, 2))
        self.enable_button = ttk.Checkbutton(
            row, text="3D URDF", variable=self.enabled, command=self.toggle
        )
        self.arrow_button = ttk.Checkbutton(
            row, text="Arrows", variable=self.arrows, command=self.request
        )
        self.reset_button = ttk.Button(
            row, text="Reset", style="Pose.TButton", command=self.reset
        )
        self.external_toggle = external_toggle
        if not external_toggle:
            self.enable_button.grid(row=0, column=0, sticky="w")
        self.info = ttk.Label(
            self, text="Live hand pose", font=fonts["small"], justify="left"
        )
        self.info.pack(fill="x", padx=10)
        self.caption = ttk.Label(self, text="", font=fonts["small"], justify="left")
        self.caption.pack(side="bottom", fill="x", padx=10, pady=4)
        self.header_layout = None
        row.bind("<Configure>", lambda e: self.layout_header(e.width))
        self.canvas = tk.Canvas(self, bg="#121e30", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<ButtonPress-1>", self.begin)
        self.canvas.bind("<B1-Motion>", self.orbit)
        self.canvas.bind("<Double-Button-1>", lambda e: self.reset())
        self.canvas.bind(
            "<MouseWheel>", lambda e: self.zoom_by(1.12 if e.delta > 0 else 1 / 1.12)
        )
        self.canvas.bind("<Button-4>", lambda e: self.zoom_by(1.12))
        self.canvas.bind("<Button-5>", lambda e: self.zoom_by(1 / 1.12))
        self.canvas.bind("<Configure>", lambda e: self.request())
        self.bind("<Map>", lambda e: self.request())
        self.render_backend = ""
        self.pose_state = "Awaiting joint feedback"
        self.info_text = "Live hand pose"
        self.caption_text = ""
        self.rendered_signature = None
        self.rendered_at = None
        self.frame_intervals = []
        self.frame_times = []
        self.render_durations = []
        self.requests_sent = 0
        self.request_queue_full = 0
        self.results_received = 0
        self.stale_results = 0
        self.render_updates = queue.Queue(maxsize=1)
        self.receiver_stop = threading.Event()
        self.receiver_thread = None
        self.image_item = None
        self.presentation_durations = []
        self.render_generation = 0
        self.next_sequence = 0
        self.rendered_sequence = -1
        self.poll_job = None

    def use_vertical_controls(self):
        """Place the three existing buttons in a thin strip beside the hand."""
        self.vertical_controls = True
        self.rail_font = self.fonts["mono"].copy()
        rail = self.enable_button.master
        rail.pack_configure(side="right", fill="y", padx=3, pady=1)
        rail.grid_propagate(False)
        rail.columnconfigure(0, weight=1)
        style = ttk.Style(self)
        style.configure(
            "Hand.Toolbutton",
            font=self.rail_font,
            anchor="center",
            padding=(2, 1),
            background="#203248",
            foreground="#e6eef9",
        )
        style.map(
            "Hand.Toolbutton",
            background=[("selected", "#106455"), ("active", "#35516b")],
        )
        buttons = (self.enable_button, self.arrow_button, self.reset_button)
        for i, (button, label) in enumerate(
            zip(buttons, ("3DURDF", "ARROWS", "RESET"))
        ):
            button.configure(style="Hand.Toolbutton", text="\n".join(label), width=1)
            button.grid(row=i, column=0, sticky="nsew", pady=1)
            rail.rowconfigure(i, weight=len(label))
        self.layout_header(rail.winfo_width())

    def layout_header(self, width):
        self.info.configure(wraplength=max(80, width))
        self.caption.configure(wraplength=max(80, width))
        columns = (self.enable_button, self.arrow_button, self.reset_button)
        if getattr(self, "vertical_controls", False):
            rail = self.enable_button.master
            # Fit all 17 upright characters including the button borders and gaps.
            line = (rail.winfo_height() - 30) / 17
            px = max(7, min(abs(self.fonts["mono"].cget("size")), int(line * 0.84)))
            self.rail_font.configure(size=-px)
            while px > 7 and self.rail_font.metrics("linespace") > line:
                px -= 1
                self.rail_font.configure(size=-px)
            rail.configure(width=max(24, self.rail_font.measure("M") + 20))
            return
        wide = width >= sum(widget.winfo_reqwidth() + 6 for widget in columns)
        pair = (
            width
            >= self.arrow_button.winfo_reqwidth()
            + self.reset_button.winfo_reqwidth()
            + 8
        )
        layout = (wide, pair, self.enabled.get())
        if layout == self.header_layout:
            return
        self.header_layout = layout
        for i, widget in enumerate(columns[1:], 1):
            if self.enabled.get():
                if self.external_toggle and pair:
                    widget.grid(row=0, column=i - 1, sticky="w")
                elif wide:
                    widget.grid(row=0, column=i, sticky="w")
                elif pair:
                    widget.grid(row=1, column=i - 1, sticky="w")
                else:
                    widget.grid(row=i, column=0, sticky="w")
            else:
                widget.grid_remove()

    def toggle(self):
        # Invalidate every in-flight frame across disable/enable transitions.
        self.render_generation += 1
        self.rendered_sequence = -1
        self.rendered_at = None
        self.layout_header(self.enable_button.master.winfo_width())
        if self.enabled.get():
            context = mp.get_context("spawn")
            self.requests = context.Queue(1)
            self.results, result_sender = context.Pipe(duplex=False)
            self.receiver_stop = threading.Event()
            self.process = context.Process(
                target=renderer_process,
                args=(self.requests, result_sender),
                daemon=True,
                name="optional-urdf-renderer",
            )
            self.process.start()
            result_sender.close()
            self.render_updates = queue.Queue(maxsize=1)
            self.receiver_thread = threading.Thread(
                target=self.receive_results,
                args=(self.results, self.receiver_stop, self.render_updates),
                daemon=True,
                name="urdf-result-reader",
            )
            self.receiver_thread.start()
            self.last_signature = None
            self.render_backend = ""
            self.update_info()
            self.request()
        else:
            self.stop_process()
            self.canvas.delete("all")
            self.image_item = None
            self.photo = None
            self.caption_text = ""
            self.caption.configure(text="")
            self.update_info()

    def stop_process(self):
        if self.poll_job is not None:
            self.after_cancel(self.poll_job)
            self.poll_job = None
        self.receiver_stop.set()
        if self.process is not None:
            process = self.process
            process.terminate()
            threading.Thread(target=process.join, daemon=True).start()
            self.process = None
        if self.requests is not None:
            self.requests.cancel_join_thread()
            self.requests.close()
        self.requests = None
        self.results = None
        self.last_signature = None
        self.desired = None
        self.receiver_thread = None
        while True:
            try:
                self.render_updates.get_nowait()
            except queue.Empty:
                break

    @staticmethod
    def receive_results(results, stop_event, updates):
        with results:
            while not stop_event.is_set():
                try:
                    if not results.poll(0.1):
                        continue
                    result = results.recv()
                except (EOFError, OSError, ValueError):
                    return
                try:
                    updates.put_nowait(result)
                except queue.Full:
                    try:
                        updates.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        updates.put_nowait(result)
                    except queue.Full:
                        pass

    def begin(self, event):
        self.drag = (event.x, event.y)

    def orbit(self, event):
        if self.drag:
            x, y = self.drag
            self.yaw += (event.x - x) * 0.012
            self.elevation = max(-1.4, min(1.4, self.elevation + (event.y - y) * 0.012))
            self.drag = (event.x, event.y)
            self.request()

    def zoom_by(self, factor):
        self.zoom = max(0.4, min(2.5, self.zoom * factor))
        self.request()

    def reset(self):
        self.yaw = 0.22
        self.elevation = 0.15
        self.zoom = 1.0
        self.request()

    def set_model(self, model):
        self.model = model
        self.request()

    def update_pose(
        self, pose, fresh, physical_forces=None, feedback_frozen=False, contact_mask=0
    ):
        self.pose = pose
        self.contact_mask = contact_mask
        if self.enabled.get():
            caption = (
                "ROS 2 sensor normals"
                if self.arrows.get()
                else "Drag to orbit · scroll to zoom"
            )
            if caption != self.caption_text:
                self.caption_text = caption
                self.caption.configure(text=caption)
            self.force_raw = None
            if self.arrows.get() and fresh and physical_forces is not None:
                from .sensor_map import PHYSICAL_TO_RAW

                raw = [None] * 30
                for i, value in enumerate(physical_forces):
                    finger, slot = divmod(i, 6)
                    raw[finger * 6 + PHYSICAL_TO_RAW[slot]] = (
                        None if value is None else round(value, 3)
                    )
                self.force_raw = tuple(raw)
            state = (
                ("Repeating UART readings" if feedback_frozen else "Live")
                if fresh
                else "Last pose · stale"
            )
            self.pose_state = state
            self.update_info()
            self.request()

    def update_info(self):
        if self.enabled.get():
            renderer = self.render_backend.partition(" · ")[0] or "Loading"
            text = f"{self.pose_state} · {renderer}"
        else:
            text = "Live hand pose"
        if text != self.info_text:
            self.info_text = text
            self.info.configure(text=text)

    def request(self):
        if (
            not self.alive
            or not self.enabled.get()
            or self.requests is None
            or not self.canvas.winfo_viewable()
        ):
            return
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if min(w, h) < 10:
            return
        factor = min(1.0, 1100 / max(w, h))
        size = (max(10, round(w * factor)), max(10, round(h * factor)))
        angles = tuple(round(v, 2) for v in (self.pose or [0.0] * 6))
        if self.last_signature and self.last_signature[0] == self.model:
            # Ignore encoder jitter below a tenth of a degree. Measure against
            # the submitted pose so sustained slow motion still accumulates.
            if max(abs(a - b) for a, b in zip(angles, self.last_signature[1])) < 0.10:
                angles = self.last_signature[1]
        self.desired = (
            self.model,
            angles,
            round(self.yaw, 4),
            round(self.elevation, 4),
            round(self.zoom, 4),
            size,
            self.force_raw if self.arrows.get() else None,
            getattr(self, "contact_mask", 0),
        )
        if getattr(self, "normalized_arrows", False):
            self.desired += (True,)
        if self.poll_job is None and self.desired != self.last_signature:
            self.poll_job = self.after_idle(self.poll)

    def poll(self):
        self.poll_job = None
        if not self.alive:
            return
        if self.enabled.get() and self.results is not None:
            import time

            now = time.monotonic()
            interval = 1 / 8 if self.render_backend.startswith("CPU") else 1 / 40
            if (
                self.canvas.winfo_viewable()
                and self.desired is not None
                and self.desired != self.last_signature
                and now - self.last_render >= interval
            ):
                try:
                    self.requests.get_nowait()
                except queue.Empty:
                    pass
                try:
                    envelope = (
                        self.render_generation,
                        self.next_sequence + 1,
                        self.desired,
                    )
                    self.requests.put_nowait(envelope)
                    self.next_sequence += 1
                    self.last_signature = self.desired
                    self.last_render = now
                    self.requests_sent += 1
                except queue.Full:
                    self.request_queue_full += 1
            try:
                generation, sequence, signature, result = (
                    self.render_updates.get_nowait()
                )
                self.results_received += 1
                # Orbit and joint pose may advance while a frame renders. Accept the
                # newest completed frame for the current model, dimensions and mode;
                # do not starve slow CPU frames or the renderer's first cold frame.
                matching_scene = (
                    self.desired is not None
                    and signature[0] == self.desired[0]
                    and signature[5] == self.desired[5]
                    and ((signature[6] is None) == (self.desired[6] is None))
                    and signature[7] == self.desired[7]
                )
                if (
                    generation == self.render_generation
                    and sequence > self.rendered_sequence
                    and matching_scene
                    and self.canvas.winfo_viewable()
                ):
                    self.rendered_sequence = sequence
                    if isinstance(result, str):
                        self.info.configure(text="Pose renderer: " + result)
                        self.stale_results += 1
                    else:
                        self.render_backend = result.info.get("renderer_backend", "")
                        self.render_durations.append(result.info.get("render_ms", 0.0))
                        del self.render_durations[:-300]
                        self.update_info()
                        present_started = time.perf_counter()
                        size = (
                            max(1, self.canvas.winfo_width()),
                            max(1, self.canvas.winfo_height()),
                        )
                        resized = (
                            result
                            if result.size == size
                            else result.resize(size, Image.Resampling.BILINEAR)
                        )
                        self.photo = photo_image(resized, self.canvas)
                        if self.image_item is None:
                            self.image_item = self.canvas.create_image(
                                self.canvas.winfo_width() / 2,
                                self.canvas.winfo_height() / 2,
                                image=self.photo,
                            )
                        else:
                            self.canvas.coords(
                                self.image_item,
                                self.canvas.winfo_width() / 2,
                                self.canvas.winfo_height() / 2,
                            )
                            self.canvas.itemconfigure(self.image_item, image=self.photo)
                        presented = time.monotonic()
                        if self.rendered_at is not None:
                            self.frame_intervals.append(presented - self.rendered_at)
                            del self.frame_intervals[:-300]
                        self.rendered_at = presented
                        self.frame_times.append(presented)
                        del self.frame_times[:-301]
                        self.rendered_signature = signature
                        self.presentation_durations.append(
                            (time.perf_counter() - present_started) * 1000
                        )
                        del self.presentation_durations[:-300]
                else:
                    self.stale_results += 1
            except queue.Empty:
                pass
            if self.canvas.winfo_viewable() and (
                self.last_signature != self.desired
                or self.rendered_sequence < self.next_sequence
            ):
                self.poll_job = self.after(8, self.poll)
            elif not self.canvas.winfo_viewable():
                self.last_signature = None

    def close(self):
        self.alive = False
        self.stop_process()
        self.photo = None
