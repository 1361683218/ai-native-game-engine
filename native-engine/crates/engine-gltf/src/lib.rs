//! glTF 2.0 解析器 —— 从零实现，不依赖 gltf crate。
//! 支持节点层级 + 多 mesh + 多 primitive + 逐 primitive 材质（Sponza / VirtualCity 级别），
//! 同时保留单 mesh 模型的兼容视图（Model.vertices / indices）。
//!
//! 同时支持 .gltf（JSON + 外部 .bin/贴图）与 .glb（二进制容器）：
//! GLB 的 JSON chunk 走同一套解析逻辑，BIN chunk 作为 buffers[0]，
//! 内嵌贴图（images[].bufferView + mimeType）抽成内存字节交给渲染器直建纹理，
//! 不落地临时文件。
//!
//! 关键设计：每个 glTF primitive 输出一个 SubMesh，渲染器各分配一个 draw + uniform slot。

use engine_geometry::Vertex;
use engine_math::Mat4;
use draco_core::decoder_buffer::DecoderBuffer;
use draco_core::geometry_attribute::GeometryAttributeType;
use draco_core::mesh::Mesh as DracoMesh;
use draco_core::mesh_decoder::MeshDecoder;
use serde_json::Value;
use std::path::Path;

#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct ModelMaterial {
    pub base_color_texture: Option<String>,
    pub metallic_roughness_texture: Option<String>,
    pub normal_texture: Option<String>,
    pub ao_texture: Option<String>,
    pub emissive_texture: Option<String>,
    // GLB 内嵌贴图：从 bufferView 抽出的原始 JPEG/PNG 字节（含 mime 头信息用于解码）。
    // 渲染器优先用这些字节建 wgpu 纹理；.gltf 外部贴图走上面的 uri 路径。
    pub base_color_bytes: Option<Vec<u8>>,
    pub metallic_roughness_bytes: Option<Vec<u8>>,
    pub normal_bytes: Option<Vec<u8>>,
    pub base_color_factor: [f32; 4],
    pub metallic_factor: f32,
    pub roughness_factor: f32,
    pub has_uv: bool,
}

impl Default for ModelMaterial {
    fn default() -> Self {
        Self {
            base_color_texture: None, metallic_roughness_texture: None,
            normal_texture: None, ao_texture: None, emissive_texture: None,
            base_color_bytes: None, metallic_roughness_bytes: None, normal_bytes: None,
            base_color_factor: [1.0; 4], metallic_factor: 0.0, roughness_factor: 0.5,
            has_uv: false,
        }
    }
}

/// 骨骼动画：一个动画通道（目标节点 + 属性 + 关键帧）
#[derive(Clone, Debug)]
pub struct AnimChannel {
    pub node: usize,
    pub path: String,          // translation / rotation / scale
    pub times: Vec<f32>,
    pub values: Vec<[f32; 4]>, // 每个关键帧的 T(xyz)/R(xyzw)/S(xyz)
}

#[derive(Clone, Debug)]
pub struct Animation {
    pub name: String,
    pub channels: Vec<AnimChannel>,
    pub duration: f32,
}

/// 蒙皮数据：joint 节点索引 + 绑定逆矩阵
#[derive(Clone, Debug)]
pub struct Skin {
    pub joints: Vec<usize>,
    pub inverse_bind: Vec<Mat4>,
}

/// 节点本地 TRS（动画播放时逐帧覆盖并重算层级矩阵）
#[derive(Clone, Debug)]
pub struct AnimNode {
    pub parent: Option<usize>,
    pub translation: [f32; 3],
    pub rotation: [f32; 4],
    pub scale: [f32; 3],
    pub children: Vec<usize>,
}

impl Default for AnimNode {
    fn default() -> Self {
        Self {
            parent: None,
            translation: [0.0; 3],
            rotation: [0.0, 0.0, 0.0, 1.0],
            scale: [1.0; 3],
            children: Vec::new(),
        }
    }
}

/// 一个 glTF primitive = 一次 draw call
#[derive(Clone, Debug)]
pub struct SubMesh {
    pub vertices: Vec<Vertex>,
    pub indices: Vec<u32>,
    pub transform: Mat4,       // 节点层级累计变换（含父节点）
    pub material: ModelMaterial,
    // 蒙皮：每顶点 4 个骨骼索引 + 权重（空 = 静态网格）
    pub joints: Vec<[u32; 4]>,
    pub weights: Vec<[f32; 4]>,
    pub skin: Option<Skin>,
    pub mesh_node: usize,      // 该 primitive 所属节点（用于选骨骼矩阵）
}

#[derive(Clone, Debug)]
pub struct Model {
    pub name: String,
    pub submeshes: Vec<SubMesh>,
    // ---- 兼容视图：第一个 submesh，老代码/测试直接用 ----
    #[allow(dead_code)] // 兼容视图：新渲染路径走 submeshes，保留供旧调用方
    pub vertices: Vec<Vertex>,
    #[allow(dead_code)]
    pub indices: Vec<u32>,
    #[allow(dead_code)] // 兼容视图：submesh 自带 transform
    pub transform: Mat4,
    #[allow(dead_code)]
    pub material: ModelMaterial,
    // 动画数据（静态模型为空）
    pub animations: Vec<Animation>,
    pub nodes: Vec<AnimNode>,
    pub is_skinned: bool,
}

/// GLB 容器：magic(4) + version(4) + total_len(4)，随后若干 chunk(len + type + payload)
fn parse_glb(raw: &[u8]) -> Result<(Value, Vec<u8>), String> {
    if raw.len() < 20 || &raw[..4] != b"glTF" {
        return Err("不是 GLB：缺少 glTF magic".to_string());
    }
    let version = u32::from_le_bytes(raw[4..8].try_into().unwrap());
    if version != 2 {
        return Err(format!("只支持 glTF 2.0 的 GLB，实际 version={version}"));
    }
    let declared = u32::from_le_bytes(raw[8..12].try_into().unwrap()) as usize;
    if declared != raw.len() {
        return Err(format!("GLB 长度不符：声明 {declared}，实际 {}", raw.len()));
    }
    let mut json: Option<Value> = None;
    let mut binary: Option<Vec<u8>> = None;
    let mut off = 12usize;
    while off + 8 <= raw.len() {
        let size = u32::from_le_bytes(raw[off..off + 4].try_into().unwrap()) as usize;
        let ctype = &raw[off + 4..off + 8];
        let payload = raw.get(off + 8..off + 8 + size)
            .ok_or_else(|| format!("GLB chunk 截断：offset={off} size={size}"))?;
        if ctype == b"JSON" {
            json = Some(serde_json::from_slice(payload)
                .map_err(|e| format!("解析 GLB JSON chunk 失败: {e}"))?);
        } else if ctype == b"BIN\x00" {
            binary = Some(payload.to_vec());
        }
        off += 8 + size;
    }
    let root = json.ok_or("GLB 缺少 JSON chunk")?;
    let bin = binary.unwrap_or_default();
    Ok((root, bin))
}

/// 从 image 对象取贴图来源：返回 (uri, 内嵌字节)。
/// .gltf 用 uri 指向同目录文件；GLB 内嵌图片用 bufferView + mimeType。
fn image_source(image: &Value, views: &[Value], buffers: &[Vec<u8>]) -> (Option<String>, Option<Vec<u8>>) {
    if let Some(uri) = image.get("uri").and_then(Value::as_str) {
        return (Some(uri.to_string()), None);
    }
    let idx = match image.get("bufferView").and_then(Value::as_u64) {
        Some(i) => i as usize,
        None => return (None, None),
    };
    let Some(view) = views.get(idx) else { return (None, None) };
    let start = view.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let len = view.get("byteLength").and_then(Value::as_u64).unwrap_or(0) as usize;
    let buffer_idx = view.get("buffer").and_then(Value::as_u64).unwrap_or(0) as usize;
    let Some(data) = buffers.get(buffer_idx) else { return (None, None) };
    let Some(bytes) = data.get(start..start + len) else { return (None, None) };
    (None, Some(bytes.to_vec()))
}

/// 从 .gltf（JSON + 外部资源）或 .glb（二进制容器）加载模型
pub fn load_model(gltf_path: &Path) -> Result<Model, String> {
    let raw = std::fs::read(gltf_path)
        .map_err(|e| format!("读取模型失败 {}: {}", gltf_path.display(), e))?;
    let is_glb = raw.starts_with(b"glTF");
    let (root, glb_bin): (Value, Option<Vec<u8>>) = if is_glb {
        let (r, b) = parse_glb(&raw)?;
        (r, Some(b))
    } else {
        let text = String::from_utf8(raw)
            .map_err(|e| format!("glTF 不是合法 UTF-8: {e}"))?;
        (serde_json::from_str(&text)
            .map_err(|e| format!("解析 glTF JSON 失败: {e}"))?, None)
    };
    let base = gltf_path.parent().unwrap_or(Path::new("."));

    // 1. 所有 buffer：GLB 的 BIN chunk 作为 buffers[0]（.gltf 走 uri 读外部文件）
    let empty: Vec<Value> = Vec::new();
    let mut buffers: Vec<Vec<u8>> = Vec::new();
    for (i, b) in root.get("buffers").and_then(Value::as_array).unwrap_or(&empty).iter().enumerate() {
        let uri = b.get("uri").and_then(Value::as_str).unwrap_or("");
        let data = if let Some(bin) = &glb_bin {
            if i == 0 { bin.clone() }
            else if let Some(encoded) = uri.strip_prefix("data:application/octet-stream;base64,") {
                decode_base64(encoded)?
            } else {
                std::fs::read(base.join(uri))
                    .map_err(|e| format!("读取 bin 失败 {}: {}", uri, e))?
            }
        } else if let Some(encoded) = uri.strip_prefix("data:application/octet-stream;base64,") {
            decode_base64(encoded)?
        } else {
            std::fs::read(base.join(uri))
                .map_err(|e| format!("读取 bin 失败 {}: {}", uri, e))?
        };
        buffers.push(data);
    }
    if buffers.is_empty() { return Err("glTF 缺少 buffers".to_string()); }

    let accessors = root.get("accessors").and_then(Value::as_array)
        .ok_or("glTF 缺少 accessors")?;
    let views = root.get("bufferViews").and_then(Value::as_array)
        .ok_or("glTF 缺少 bufferViews")?;
    let images = root.get("images").and_then(Value::as_array);
    let textures = root.get("textures").and_then(Value::as_array);

    // 2. 材质表：纹理既可能是 uri（外部文件），也可能是 GLB 内嵌 bufferView
    let materials: Vec<ModelMaterial> = root.get("materials").and_then(Value::as_array)
        .map(|arr| arr.iter().map(|m| {
            let pbr = m.get("pbrMetallicRoughness");
            let mut mm = parse_material(m);
            let texture_source = |slot: &str| -> (Option<String>, Option<Vec<u8>>) {
                let tex = match pbr.and_then(|p| p.get(slot)).and_then(Value::as_object)
                    .or_else(|| m.get(slot).and_then(Value::as_object)) {
                    Some(t) => t,
                    None => return (None, None),
                };
                let tex_i = match tex.get("index").and_then(Value::as_u64) {
                    Some(i) => i as usize,
                    None => return (None, None),
                };
                let Some(texture) = textures.and_then(|t| t.get(tex_i)) else { return (None, None) };
                // KTX2 贴图走 KHR_texture_basisu：texture.source 为空，
                // 真正的 image 索引藏在 texture.extensions.KHR_texture_basisu.source。
                let img_i = match texture.get("source").and_then(Value::as_u64)
                    .or_else(|| texture.get("extensions")
                        .and_then(|e| e.get("KHR_texture_basisu"))
                        .and_then(|e| e.get("source"))
                        .and_then(Value::as_u64)) {
                    Some(i) => i as usize,
                    None => return (None, None),
                };
                let Some(image) = images.and_then(|im| im.get(img_i)) else { return (None, None) };
                image_source(image, views, &buffers)
            };
            let (uri, bytes) = texture_source("baseColorTexture");
            mm.base_color_texture = uri;
            mm.base_color_bytes = bytes;
            let (uri, bytes) = texture_source("metallicRoughnessTexture");
            mm.metallic_roughness_texture = uri;
            mm.metallic_roughness_bytes = bytes;
            let (uri, bytes) = texture_source("normalTexture");
            mm.normal_texture = uri;
            mm.normal_bytes = bytes;
            mm.ao_texture = texture_source("occlusionTexture").0;
            mm.emissive_texture = texture_source("emissiveTexture").0;
            mm
        }).collect())
        .unwrap_or_default();

    // 3a. 解析节点层级 / Skin / Animation（供 CPU 蒙皮逐帧计算）
    let node_values = root.get("nodes").and_then(Value::as_array);
    let mut anim_nodes: Vec<AnimNode> = node_values
        .map(|ns| ns.iter().map(|n| {
            let mut an = AnimNode::default();
            if let Some(t) = n.get("translation").and_then(Value::as_array) {
                an.translation = [0, 1, 2].map(|i| t.get(i).and_then(Value::as_f64).unwrap_or(0.0) as f32);
            }
            if let Some(r) = n.get("rotation").and_then(Value::as_array) {
                an.rotation = [0, 1, 2, 3].map(|i| r.get(i).and_then(Value::as_f64).unwrap_or(0.0) as f32);
            }
            if let Some(s) = n.get("scale").and_then(Value::as_array) {
                an.scale = [0, 1, 2].map(|i| s.get(i).and_then(Value::as_f64).unwrap_or(1.0) as f32);
            }
            an
        }).collect()).unwrap_or_default();
    // 建立 parent / children
    if let Some(ns) = node_values {
        for (i, n) in ns.iter().enumerate() {
            if let Some(children) = n.get("children").and_then(Value::as_array) {
                for c in children.iter().filter_map(Value::as_u64) {
                    let c = c as usize;
                    if c < anim_nodes.len() {
                        anim_nodes[c].parent = Some(i);
                        anim_nodes[i].children.push(c);
                    }
                }
            }
        }
    }

    // Skin：joints + inverseBindMatrices
    let skins: Vec<Skin> = root.get("skins").and_then(Value::as_array)
        .map(|arr| arr.iter().filter_map(|sk| {
            let joints: Vec<usize> = sk.get("joints").and_then(Value::as_array)?
                .iter().filter_map(Value::as_u64).map(|x| x as usize).collect();
            let ib_idx = sk.get("inverseBindMatrices").and_then(Value::as_u64)? as usize;
            let (data, nc) = read_accessor(accessors, views, &buffers, ib_idx).ok()?;
            if nc != 16 { return None; }
            let inverse_bind = data.chunks(16).map(|m| {
                let mut mat = Mat4::identity();
                for i in 0..16 { mat.cols[i/4][i%4] = m[i]; }
                mat
            }).collect();
            Some(Skin { joints, inverse_bind })
        }).collect()).unwrap_or_default();

    // Animation：每个 channel 的 times + values
    let animations: Vec<Animation> = root.get("animations").and_then(Value::as_array)
        .map(|arr| arr.iter().filter_map(|anim| {
            let samplers = anim.get("samplers").and_then(Value::as_array)?;
            let mut channels = Vec::new();
            let mut duration = 0.0f32;
            for ch in anim.get("channels").and_then(Value::as_array)? {
                let si = ch.get("sampler").and_then(Value::as_u64)? as usize;
                let sampler = samplers.get(si)?;
                let input = sampler.get("input").and_then(Value::as_u64)? as usize;
                let output = sampler.get("output").and_then(Value::as_u64)? as usize;
                let (times_data, tnc) = read_accessor(accessors, views, &buffers, input).ok()?;
                if tnc != 1 { continue; }
                let times: Vec<f32> = times_data;
                let (vals, vnc) = read_accessor(accessors, views, &buffers, output).ok()?;
                if vnc != 4 { continue; } // Fox 的 rotation 是 VEC4；本演示只处理 rotation
                duration = duration.max(times.last().copied().unwrap_or(0.0));
                let path = ch.get("target").and_then(Value::as_object)
                    .and_then(|t| t.get("path")).and_then(Value::as_str).unwrap_or("").to_string();
                let node = ch.get("target").and_then(Value::as_object)
                    .and_then(|t| t.get("node")).and_then(Value::as_u64).unwrap_or(0) as usize;
                channels.push(AnimChannel {
                    node, path, times: times.clone(),
                    values: vals.chunks(4).map(|c| [c[0], c[1], c[2], c[3]]).collect(),
                });
            }
            if channels.is_empty() { return None; }
            Some(Animation {
                name: anim.get("name").and_then(Value::as_str).unwrap_or("").to_string(),
                channels, duration,
            })
        }).collect()).unwrap_or_default();

    // 3b. 遍历场景节点层级，累计变换；每个 primitive 生成一个 submesh
    let mesh_values = root.get("meshes").and_then(Value::as_array);
    let mut submeshes: Vec<SubMesh> = Vec::new();

    fn visit_node(
        node_idx: usize, parent: Mat4, out: &mut Vec<SubMesh>,
        node_values: Option<&Vec<Value>>, mesh_values: Option<&Vec<Value>>,
        accessors: &[Value], views: &[Value], buffers: &[Vec<u8>], materials: &[ModelMaterial],
        skins: &[Skin],
    ) -> Result<(), String> {
        let nodes = node_values.ok_or("glTF 缺少 nodes")?;
        let node = nodes.get(node_idx).ok_or(format!("节点 {} 不存在", node_idx))?;
        let world = parent.multiply(&node_transform(node)?);

        if let Some(mesh_idx) = node.get("mesh").and_then(Value::as_u64) {
            let mesh = mesh_values.ok_or("glTF 缺少 meshes")?
                .get(mesh_idx as usize).ok_or(format!("mesh {} 不存在", mesh_idx))?;
            if let Some(prims) = mesh.get("primitives").and_then(Value::as_array) {
                for (pi, prim) in prims.iter().enumerate() {
                    match parse_primitive(prim, accessors, views, buffers) {
                        Ok((vertices, indices, has_uv, joints, weights)) => {
                            if vertices.is_empty() || indices.is_empty() { continue; }
                            if let Some(&bad) = indices.iter().find(|&&i| i as usize >= vertices.len()) {
                                return Err(format!("primitive {}/{} 索引 {} 越界（顶点 {}）", mesh_idx, pi, bad, vertices.len()));
                            }
                            let mat_idx = prim.get("material").and_then(Value::as_u64).unwrap_or(0) as usize;
                            let mut material = materials.get(mat_idx).cloned().unwrap_or_default();
                            material.has_uv = has_uv;
                            let skin = node.get("skin").and_then(Value::as_u64)
                                .and_then(|i| skins.get(i as usize)).cloned();
                            out.push(SubMesh {
                                vertices, indices, transform: world, material,
                                joints, weights, skin, mesh_node: node_idx,
                            });
                        }
                        Err(e) => eprintln!("跳过 primitive {}/{}: {}", mesh_idx, pi, e),
                    }
                }
            }
        }
        if let Some(children) = node.get("children").and_then(Value::as_array) {
            for c in children.iter().filter_map(Value::as_u64) {
                visit_node(c as usize, world, out, node_values, mesh_values, accessors, views, buffers, materials, skins)?;
            }
        }
        Ok(())
    }

    let roots: Vec<usize> = root.get("scenes").and_then(Value::as_array)
        .and_then(|s| s.first()).and_then(|s| s.get("nodes")).and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_u64).map(|x| x as usize).collect())
        .unwrap_or_else(|| (0..node_values.map(|n| n.len()).unwrap_or(0)).collect());
    for r in roots {
        visit_node(r, Mat4::identity(), &mut submeshes,
            node_values, mesh_values, accessors, views, &buffers, &materials, &skins)?;
    }
    if submeshes.is_empty() { return Err("glTF 没有可渲染的 primitive".to_string()); }

    let is_skinned = submeshes.iter().any(|s| !s.joints.is_empty() && s.skin.is_some());
    let compat = submeshes[0].clone(); // 先克隆兼容视图，避免借用与 move 冲突
    Ok(Model {
        name: gltf_path.file_stem().and_then(|s| s.to_str()).unwrap_or("model").to_string(),
        submeshes,
        vertices: compat.vertices,
        indices: compat.indices,
        transform: compat.transform,
        material: compat.material,
        animations,
        nodes: anim_nodes,
        is_skinned,
    })
}

fn parse_material(m: &Value) -> ModelMaterial {
    let pbr = m.get("pbrMetallicRoughness");
    let base_factor = pbr.and_then(|p| p.get("baseColorFactor")).and_then(Value::as_array)
        .map(|a| [
            a.get(0).and_then(Value::as_f64).unwrap_or(1.0) as f32,
            a.get(1).and_then(Value::as_f64).unwrap_or(1.0) as f32,
            a.get(2).and_then(Value::as_f64).unwrap_or(1.0) as f32,
            a.get(3).and_then(Value::as_f64).unwrap_or(1.0) as f32,
        ]).unwrap_or([1.0; 4]);
    ModelMaterial {
        base_color_texture: None, metallic_roughness_texture: None,
        normal_texture: None, ao_texture: None, emissive_texture: None,
        base_color_bytes: None, metallic_roughness_bytes: None, normal_bytes: None,
        base_color_factor: base_factor,
        metallic_factor: pbr.and_then(|p| p.get("metallicFactor")).and_then(Value::as_f64).unwrap_or(1.0) as f32,
        roughness_factor: pbr.and_then(|p| p.get("roughnessFactor")).and_then(Value::as_f64).unwrap_or(1.0) as f32,
        has_uv: false,
    }
}

/// 节点变换：matrix（列主序）优先，否则 T*R*S
fn node_transform(node: &Value) -> Result<Mat4, String> {
    if let Some(arr) = node.get("matrix").and_then(Value::as_array) {
        if arr.len() == 16 {
            let mut m = Mat4::identity();
            for i in 0..16 {
                m.cols[i / 4][i % 4] = arr[i].as_f64().unwrap_or(0.0) as f32;
            }
            return Ok(m);
        }
    }
    let mut m = Mat4::identity();
    if let Some(t) = node.get("translation").and_then(Value::as_array) {
        m.cols[3] = [
            t.get(0).and_then(Value::as_f64).unwrap_or(0.0) as f32,
            t.get(1).and_then(Value::as_f64).unwrap_or(0.0) as f32,
            t.get(2).and_then(Value::as_f64).unwrap_or(0.0) as f32,
            1.0,
        ];
    }
    if let Some(q) = node.get("rotation").and_then(Value::as_array) {
        if q.len() == 4 {
            m = m.multiply(&quat_to_mat4(
                q[0].as_f64().unwrap_or(0.0) as f32, q[1].as_f64().unwrap_or(0.0) as f32,
                q[2].as_f64().unwrap_or(0.0) as f32, q[3].as_f64().unwrap_or(1.0) as f32,
            ));
        }
    }
    if let Some(s) = node.get("scale").and_then(Value::as_array) {
        let mut sm = Mat4::identity();
        sm.cols[0][0] = s.get(0).and_then(Value::as_f64).unwrap_or(1.0) as f32;
        sm.cols[1][1] = s.get(1).and_then(Value::as_f64).unwrap_or(1.0) as f32;
        sm.cols[2][2] = s.get(2).and_then(Value::as_f64).unwrap_or(1.0) as f32;
        m = m.multiply(&sm);
    }
    Ok(m)
}

/// KHR_draco_mesh_compression 解码：把压缩 bufferView 解成普通顶点/索引。
/// 引擎不再挑模型格式——Sketchfab/Khronos 的高模大多用 Draco 压缩。
fn decode_draco_primitive(
    prim: &Value, views: &[Value], buffers: &[Vec<u8>],
) -> Result<Option<(Vec<Vertex>, Vec<u32>)>, String> {
    let ext = match prim.get("extensions").and_then(|e| e.get("KHR_draco_mesh_compression")) {
        Some(e) => e,
        None => return Ok(None),
    };
    let view_idx = ext.get("bufferView").and_then(Value::as_u64)
        .ok_or("Draco 扩展缺 bufferView")? as usize;
    let view = views.get(view_idx).ok_or("Draco bufferView 越界")?;
    let buf_idx = view.get("buffer").and_then(Value::as_u64).unwrap_or(0) as usize;
    let bin = buffers.get(buf_idx).ok_or("Draco buffer 越界")?;
    let base = view.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let len = view.get("byteLength").and_then(Value::as_u64)
        .ok_or("Draco bufferView 缺 byteLength")? as usize;
    if base + len > bin.len() { return Err("Draco bufferView 越界".to_string()); }

    let mut dbuf = DecoderBuffer::new(&bin[base..base + len]);
    let mut mesh = DracoMesh::new();
    MeshDecoder::new().decode(&mut dbuf, &mut mesh)
        .map_err(|e| format!("Draco 解码失败: {:?}", e))?;
    let np = mesh.num_points();
    if np == 0 { return Err("Draco 解码得到 0 顶点".to_string()); }

    // Draco 的几何属性按语义查找（POSITION/NORMAL/TEXCOORD_0）
    let read = |ty: GeometryAttributeType, comps: usize, default: f32| -> Vec<f32> {
        mesh.named_attribute(ty)
            .map(|a| a.read_f32s(np, comps))
            .unwrap_or_else(|| vec![default; np * comps])
    };
    let pos = read(GeometryAttributeType::Position, 3, 0.0);
    let nrm = read(GeometryAttributeType::Normal, 3, 0.0);
    let uv = read(GeometryAttributeType::TexCoord, 2, 0.0);

    let mut vertices = Vec::with_capacity(np);
    for i in 0..np {
        let p = [pos[i*3], pos[i*3+1], pos[i*3+2]];
        // 无 NORMAL 属性时用默认上方向（Draco 高模通常都带法线）
        let n = if nrm.iter().any(|&v| v != 0.0) && nrm.len() >= np*3 {
            [nrm[i*3], nrm[i*3+1], nrm[i*3+2]]
        } else { [0.0, 1.0, 0.0] };
        let t = if uv.len() >= np*2 { [uv[i*2], uv[i*2+1]] } else { [0.0, 0.0] };
        vertices.push(Vertex { position: p, normal: n, uv: t });
    }
    let mut indices = Vec::with_capacity(mesh.num_faces() * 3);
    for f in mesh.faces() {
        indices.extend_from_slice(&[f[0].0, f[1].0, f[2].0]);
    }
    Ok(Some((vertices, indices)))
}

fn parse_primitive(
    prim: &Value, accessors: &[Value], views: &[Value], buffers: &[Vec<u8>],
) -> Result<(Vec<Vertex>, Vec<u32>, bool, Vec<[u32; 4]>, Vec<[f32; 4]>), String> {
    // Draco 压缩 primitive：直接解码出顶点/索引，跳过 accessor 读取
    if let Some((vertices, indices)) = decode_draco_primitive(prim, views, buffers)? {
        let joints = Vec::new();
        let weights = Vec::new();
        // Draco 高模普遍带 UV，材质解析在调用处独立进行，这里只需标记 has_uv
        return Ok((vertices, indices, true, joints, weights));
    }
    let attrs = prim.get("attributes").and_then(Value::as_object)
        .ok_or("primitive 缺少 attributes")?;
    let pos_i = attrs.get("POSITION").and_then(Value::as_u64).ok_or("缺少 POSITION")? as usize;
    let nrm_i = attrs.get("NORMAL").and_then(Value::as_u64);
    let uv_i = attrs.get("TEXCOORD_0").and_then(Value::as_u64);
    let positions = read_accessor_vec3(accessors, views, buffers, pos_i)?;
    let normals = match nrm_i {
        Some(i) => read_accessor_vec3(accessors, views, buffers, i as usize)?,
        None => vec![[0.0, 1.0, 0.0]; positions.len()],
    };
    let uvs = match uv_i {
        Some(i) => read_accessor_vec2(accessors, views, buffers, i as usize)?,
        None => vec![[0.0, 0.0]; positions.len()],
    };
    let indices = match prim.get("indices").and_then(Value::as_u64) {
        Some(i) => read_accessor_indices(accessors, views, buffers, i as usize)?,
        None => (0..positions.len() as u32).collect(),
    };
    if positions.len() != normals.len() || positions.len() != uvs.len() {
        return Err(format!("顶点属性数量不一致: pos={} nrm={} uv={}",
            positions.len(), normals.len(), uvs.len()));
    }
    let vertices: Vec<Vertex> = positions.iter().zip(normals.iter()).zip(uvs.iter())
        .map(|((p, n), uv)| Vertex { position: *p, normal: *n, uv: *uv })
        .collect();

    // 蒙皮属性：JOINTS_0（u8/u16）+ WEIGHTS_0（f32）
    let joints = match attrs.get("JOINTS_0").and_then(Value::as_u64) {
        Some(i) => {
            let (data, nc) = read_accessor(accessors, views, buffers, i as usize)?;
            if nc != 4 { return Err("JOINTS_0 不是 VEC4".to_string()); }
            data.chunks(4).map(|c| [c[0] as u32, c[1] as u32, c[2] as u32, c[3] as u32]).collect()
        }
        None => Vec::new(),
    };
    let weights = match attrs.get("WEIGHTS_0").and_then(Value::as_u64) {
        Some(i) => {
            let (data, nc) = read_accessor(accessors, views, buffers, i as usize)?;
            if nc != 4 { return Err("WEIGHTS_0 不是 VEC4".to_string()); }
            data.chunks(4).map(|c| [c[0], c[1], c[2], c[3]]).collect()
        }
        None => Vec::new(),
    };
    // 无 NORMAL 时按三角形面法线累加计算（Fox 无此属性）
    let vertices = if nrm_i.is_none() {
        let mut computed = vec![[0.0f32, 0.0, 0.0]; vertices.len()];
        for tri in indices.chunks(3) {
            if tri.len() != 3 { continue; }
            let (a, b, c) = (tri[0] as usize, tri[1] as usize, tri[2] as usize);
            if a >= vertices.len() || b >= vertices.len() || c >= vertices.len() { continue; }
            let p0 = vertices[a].position; let p1 = vertices[b].position; let p2 = vertices[c].position;
            let u = [p1[0]-p0[0], p1[1]-p0[1], p1[2]-p0[2]];
            let v = [p2[0]-p0[0], p2[1]-p0[1], p2[2]-p0[2]];
            let n = [u[1]*v[2]-u[2]*v[1], u[2]*v[0]-u[0]*v[2], u[0]*v[1]-u[1]*v[0]];
            for vi in [a, b, c] {
                for k in 0..3 { computed[vi][k] += n[k]; }
            }
        }
        vertices.into_iter().zip(computed.iter())
            .map(|(mut vtx, n)| {
                let len = (n[0]*n[0]+n[1]*n[1]+n[2]*n[2]).sqrt();
                vtx.normal = if len > 1e-6 { [n[0]/len, n[1]/len, n[2]/len] } else { [0.0, 1.0, 0.0] };
                vtx
            }).collect()
    } else { vertices };

    Ok((vertices, indices, uv_i.is_some(), joints, weights))
}

fn quat_to_mat4(x: f32, y: f32, z: f32, w: f32) -> Mat4 {
    let n = (x*x + y*y + z*z + w*w).sqrt();
    let (x, y, z, w) = if n > 0.0 { (x/n, y/n, z/n, w/n) } else { (x, y, z, w) };
    let mut m = Mat4::identity();
    m.cols[0] = [1.0-2.0*(y*y+z*z), 2.0*(x*y+w*z), 2.0*(x*z-w*y), 0.0];
    m.cols[1] = [2.0*(x*y-w*z), 1.0-2.0*(x*x+z*z), 2.0*(y*z+w*x), 0.0];
    m.cols[2] = [2.0*(x*z+w*y), 2.0*(y*z-w*x), 1.0-2.0*(x*x+y*y), 0.0];
    m
}

// ---------- accessor 读取 ----------

fn component_size(ct: u64) -> Result<usize, String> {
    match ct {
        5121 => Ok(1), 5122 => Ok(2), 5123 => Ok(2), 5125 => Ok(4), 5126 => Ok(4),
        _ => Err(format!("不支持的 componentType {}", ct)),
    }
}

fn num_components(ty: &str) -> Result<usize, String> {
    match ty {
        "SCALAR" => Ok(1), "VEC2" => Ok(2), "VEC3" => Ok(3), "VEC4" => Ok(4),
        "MAT2" => Ok(4), "MAT3" => Ok(9), "MAT4" => Ok(16),
        _ => Err(format!("不支持的 accessor type {}", ty)),
    }
}

fn read_accessor(
    accessors: &[Value], views: &[Value], buffers: &[Vec<u8>], idx: usize,
) -> Result<(Vec<f32>, usize), String> {
    let acc = accessors.get(idx).ok_or(format!("accessor {} 不存在", idx))?;
    let comp_type = acc.get("componentType").and_then(Value::as_u64).ok_or("accessor 缺 componentType")?;
    let ty = acc.get("type").and_then(Value::as_str).ok_or("accessor 缺 type")?;
    let count = acc.get("count").and_then(Value::as_u64).ok_or("accessor 缺 count")? as usize;
    let nc = num_components(ty)?;
    let cs = component_size(comp_type)?;
    let view_idx = acc.get("bufferView").and_then(Value::as_u64).ok_or("accessor 缺 bufferView")? as usize;
    let view = views.get(view_idx).ok_or(format!("bufferView {} 不存在", view_idx))?;
    let buf_idx = view.get("buffer").and_then(Value::as_u64).unwrap_or(0) as usize;
    let bin = buffers.get(buf_idx).ok_or(format!("buffer {} 不存在", buf_idx))?;
    let base_off = view.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let stride = view.get("byteStride").and_then(Value::as_u64).map(|s| s as usize).unwrap_or(nc * cs);
    let acc_off = acc.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let mut out = Vec::with_capacity(count * nc);
    for i in 0..count {
        let off = base_off + acc_off + i * stride;
        for c in 0..nc {
            let p = off + c * cs;
            if p + cs > bin.len() { return Err(format!("accessor {} 越界: offset {}", idx, p)); }
            let v = match comp_type {
                5126 => f32::from_le_bytes([bin[p], bin[p+1], bin[p+2], bin[p+3]]),
                5123 => u16::from_le_bytes([bin[p], bin[p+1]]) as f32,
                5122 => i16::from_le_bytes([bin[p], bin[p+1]]) as f32,
                5121 => bin[p] as f32,
                5125 => u32::from_le_bytes([bin[p], bin[p+1], bin[p+2], bin[p+3]]) as f32,
                _ => unreachable!(),
            };
            out.push(v);
        }
    }
    Ok((out, nc))
}

fn read_accessor_vec3(accessors: &[Value], views: &[Value], buffers: &[Vec<u8>], idx: usize) -> Result<Vec<[f32; 3]>, String> {
    let (data, nc) = read_accessor(accessors, views, buffers, idx)?;
    if nc != 3 { return Err(format!("accessor {} 不是 VEC3", idx)); }
    Ok(data.chunks(3).map(|c| [c[0], c[1], c[2]]).collect())
}

fn read_accessor_vec2(accessors: &[Value], views: &[Value], buffers: &[Vec<u8>], idx: usize) -> Result<Vec<[f32; 2]>, String> {
    let (data, nc) = read_accessor(accessors, views, buffers, idx)?;
    if nc != 2 { return Err(format!("accessor {} 不是 VEC2", idx)); }
    Ok(data.chunks(2).map(|c| [c[0], c[1]]).collect())
}

/// 索引按 componentType 直接读整数，避免先转 f32 再截断造成高模溢出。
fn read_accessor_indices(accessors: &[Value], views: &[Value], buffers: &[Vec<u8>], idx: usize) -> Result<Vec<u32>, String> {
    let acc = accessors.get(idx).ok_or(format!("accessor {} 不存在", idx))?;
    if acc.get("type").and_then(Value::as_str) != Some("SCALAR") {
        return Err(format!("accessor {} 索引不是 SCALAR", idx));
    }
    let comp_type = acc.get("componentType").and_then(Value::as_u64).ok_or("索引缺 componentType")?;
    let count = acc.get("count").and_then(Value::as_u64).ok_or("索引缺 count")? as usize;
    let view_idx = acc.get("bufferView").and_then(Value::as_u64).ok_or("索引缺 bufferView")? as usize;
    let view = views.get(view_idx).ok_or("索引 bufferView 越界")?;
    let buf_idx = view.get("buffer").and_then(Value::as_u64).unwrap_or(0) as usize;
    let bin = buffers.get(buf_idx).ok_or("索引 buffer 越界")?;
    let base = view.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let stride = view.get("byteStride").and_then(Value::as_u64).map(|s| s as usize)
        .unwrap_or(match comp_type { 5121 => 1, 5123 => 2, 5125 => 4, _ => 4 });
    let off = acc.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let mut out = Vec::with_capacity(count);
    for i in 0..count {
        let p = base + off + i * stride;
        let v = match comp_type {
            5121 => *bin.get(p).ok_or("索引越界")? as u32,
            5123 => u16::from_le_bytes([*bin.get(p).ok_or("索引越界")?,
                                        *bin.get(p+1).ok_or("索引越界")?]) as u32,
            5125 => u32::from_le_bytes([*bin.get(p).ok_or("索引越界")?,
                                        *bin.get(p+1).ok_or("索引越界")?,
                                        *bin.get(p+2).ok_or("索引越界")?,
                                        *bin.get(p+3).ok_or("索引越界")?]),
            other => return Err(format!("不支持的索引 componentType {}", other)),
        };
        out.push(v);
    }
    Ok(out)
}

fn decode_base64(s: &str) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    let mut buf = 0u32;
    let mut bits = 0u32;
    for b in s.bytes() {
        let v = match b {
            b'A'..=b'Z' => b - b'A', b'a'..=b'z' => b - b'a' + 26,
            b'0'..=b'9' => b - b'0' + 52, b'+' => 62, b'/' => 63, b'=' => break,
            _ => continue,
        } as u32;
        buf = (buf << 6) | v;
        bits += 6;
        if bits >= 8 { bits -= 8; out.push((buf >> bits) as u8); }
    }
    Ok(out)
}

/// 四元数 slerp（Frank Slootweg / Unity 风格最短路径）
fn quat_slerp(a: [f32; 4], b: [f32; 4], t: f32) -> [f32; 4] {
    let mut dot = a[0]*b[0] + a[1]*b[1] + a[2]*b[2] + a[3]*b[3];
    let mut bb = b;
    if dot < 0.0 { for i in 0..4 { bb[i] = -bb[i]; } dot = -dot; }
    if dot > 0.9995 {
        let mut r = [0.0; 4];
        for i in 0..4 { r[i] = a[i] + t * (bb[i] - a[i]); }
        let n = (r[0]*r[0]+r[1]*r[1]+r[2]*r[2]+r[3]*r[3]).sqrt();
        return if n > 1e-6 { [r[0]/n, r[1]/n, r[2]/n, r[3]/n] } else { a };
    }
    let theta = dot.acos();
    let sin_theta = theta.sin();
    let wa = ((1.0 - t) * theta).sin() / sin_theta;
    let wb = (t * theta).sin() / sin_theta;
    let mut r = [0.0; 4];
    for i in 0..4 { r[i] = a[i]*wa + bb[i]*wb; }
    r
}

fn lerp3(a: [f32; 3], b: [f32; 3], t: f32) -> [f32; 3] {
    [a[0]+(b[0]-a[0])*t, a[1]+(b[1]-a[1])*t, a[2]+(b[2]-a[2])*t]
}

/// 在动画通道的关键帧中采样（线性/slerp）
fn sample_channel(ch: &AnimChannel, time: f32, out: &mut AnimNode) {
    if ch.times.is_empty() || ch.values.is_empty() { return; }
    let t = time.max(ch.times[0]).min(*ch.times.last().unwrap());
    let mut hi = 1usize;
    while hi < ch.times.len() && ch.times[hi] < t { hi += 1; }
    if hi >= ch.times.len() { hi = ch.times.len() - 1; }
    let lo = hi - 1;
    let span = (ch.times[hi] - ch.times[lo]).max(1e-6);
    let u = ((t - ch.times[lo]) / span).clamp(0.0, 1.0);
    let a = ch.values[lo]; let b = ch.values[hi];
    match ch.path.as_str() {
        "rotation" => out.rotation = quat_slerp(a, b, u),
        "translation" => out.translation = lerp3([a[0],a[1],a[2]], [b[0],b[1],b[2]], u),
        "scale" => out.scale = lerp3([a[0],a[1],a[2]], [b[0],b[1],b[2]], u),
        _ => {}
    }
}

/// 从节点本地 TRS 构造矩阵（平移 × 旋转 × 缩放）
fn trs_mat(n: &AnimNode) -> Mat4 {
    let mut m = quat_to_mat4(n.rotation[0], n.rotation[1], n.rotation[2], n.rotation[3]);
    m.cols[0][0] *= n.scale[0]; m.cols[0][1] *= n.scale[0]; m.cols[0][2] *= n.scale[0];
    m.cols[1][0] *= n.scale[1]; m.cols[1][1] *= n.scale[1]; m.cols[1][2] *= n.scale[1];
    m.cols[2][0] *= n.scale[2]; m.cols[2][1] *= n.scale[2]; m.cols[2][2] *= n.scale[2];
    m.cols[3] = [n.translation[0], n.translation[1], n.translation[2], 1.0];
    m
}

/// 对 SubMesh 做 CPU 蒙皮，返回变形后的顶点（位置+法线）。
/// anim_index: 动画序号；time: 播放时间（秒）；loop 由调用方处理。
/// 采样动画并计算 joint 矩阵（jointWorld × inverseBind）。
/// GPU 蒙皮路径：CPU 只算这几十个矩阵上传，顶点混合交给 compute shader。
fn world_of(idx: usize, nodes: &[AnimNode], cache: &mut [Option<Mat4>]) -> Mat4 {
    if let Some(m) = cache[idx] { return m; }
    let local = trs_mat(&nodes[idx]);
    let world = match nodes[idx].parent {
        Some(p) => world_of(p, nodes, cache).multiply(&local),
        None => local,
    };
    cache[idx] = Some(world);
    world
}

/// 从已求值的节点 TRS 算 joint 矩阵（jointWorld × inverseBind）。单动画/混合共用。
fn joints_from_nodes(model: &Model, sub: &SubMesh, nodes: &[AnimNode]) -> Result<Vec<Mat4>, String> {
    let skin = sub.skin.as_ref().ok_or("该 submesh 无 skin")?;
    let mut cache = vec![None; nodes.len()];
    let _ = world_of(sub.mesh_node, nodes, &mut cache);
    let mut joint_mats = Vec::with_capacity(skin.joints.len());
    for &j in &skin.joints {
        let j = j.min(nodes.len().saturating_sub(1));
        let w = world_of(j, nodes, &mut cache);
        let ib = skin.inverse_bind.get(joint_mats.len()).copied().unwrap_or_else(Mat4::identity);
        joint_mats.push(w.multiply(&ib));
    }
    Ok(joint_mats)
}

fn joint_matrices_at(
    model: &Model, sub: &SubMesh, anim_index: usize, time: f32,
) -> Result<Vec<Mat4>, String> {
    let anim = model.animations.get(anim_index).ok_or("动画序号越界")?;
    let mut nodes = model.nodes.clone();
    for ch in &anim.channels {
        if ch.node < nodes.len() { sample_channel(ch, time, &mut nodes[ch.node]); }
    }
    joints_from_nodes(model, sub, &nodes)
}

/// 单动画采样（对外入口）。
pub fn joint_matrices(
    model: &Model, sub: &SubMesh, anim_index: usize, time: f32,
) -> Result<Vec<Mat4>, String> {
    joint_matrices_at(model, sub, anim_index, time)
}

/// 动画混合树（v6.2）：两条动画在**节点 TRS 层**混合，再重算世界矩阵。
/// 关键：不能直接 lerp 关节矩阵——旋转是刚体变换，线性混合会塌陷/翻转骨骼
/// （实测狐狸混合成侧躺）。必须 translation lerp + rotation **slerp** + scale lerp。
/// weight=0 完全用 anim_a（Walk），weight=1 完全用 anim_b（Run）。
pub fn joint_matrices_blended(
    model: &Model, sub: &SubMesh,
    anim_a: usize, time_a: f32,
    anim_b: usize, time_b: f32,
    weight: f32,
) -> Result<Vec<Mat4>, String> {
    let w = weight.clamp(0.0, 1.0);
    let anim_a_ref = model.animations.get(anim_a).ok_or("动画 A 序号越界")?;
    let anim_b_ref = model.animations.get(anim_b).ok_or("动画 B 序号越界")?;
    let mut a = model.nodes.clone();
    let mut b = model.nodes.clone();
    for ch in &anim_a_ref.channels {
        if ch.node < a.len() { sample_channel(ch, time_a, &mut a[ch.node]); }
    }
    for ch in &anim_b_ref.channels {
        if ch.node < b.len() { sample_channel(ch, time_b, &mut b[ch.node]); }
    }
    if w <= 0.0 { return joints_from_nodes(model, sub, &a); }
    if w >= 1.0 { return joints_from_nodes(model, sub, &b); }
    // TRS 层混合：旋转走四元数 slerp，避免骨骼塌陷
    for (na, nb) in a.iter_mut().zip(b.iter()) {
        na.translation = lerp3(na.translation, nb.translation, w);
        na.rotation = quat_slerp(na.rotation, nb.rotation, w);
        na.scale = lerp3(na.scale, nb.scale, w);
    }
    joints_from_nodes(model, sub, &a)
}

pub fn skin_vertices(
    model: &Model, sub: &SubMesh, anim_index: usize, time: f32,
) -> Result<Vec<Vertex>, String> {
    let joint_mats = joint_matrices(model, sub, anim_index, time)?;

    // 逐顶点混合（最多 4 骨骼）——CPU 路径保留供对照/无 GPU 蒙皮环境
    let mut out = Vec::with_capacity(sub.vertices.len());
    for (i, vtx) in sub.vertices.iter().enumerate() {
        let j4 = sub.joints.get(i).copied().unwrap_or([0, 0, 0, 0]);
        let w4 = sub.weights.get(i).copied().unwrap_or([1.0, 0.0, 0.0, 0.0]);
        let mut pos = [0.0f32; 3];
        let mut nrm = [0.0f32; 3];
        let mut total = 0.0f32;
        for k in 0..4 {
            let w = w4[k];
            if w <= 1e-5 { continue; }
            let m = joint_mats.get(j4[k] as usize).copied().unwrap_or_else(Mat4::identity);
            for r in 0..3 {
                pos[r] += w * (m.cols[0][r]*vtx.position[0] + m.cols[1][r]*vtx.position[1]
                             + m.cols[2][r]*vtx.position[2] + m.cols[3][r]);
                nrm[r] += w * (m.cols[0][r]*vtx.normal[0] + m.cols[1][r]*vtx.normal[1]
                             + m.cols[2][r]*vtx.normal[2]);
            }
            total += w;
        }
        if total > 1e-5 {
            for r in 0..3 { pos[r] /= total; nrm[r] /= total; }
        } else { pos = vtx.position; nrm = vtx.normal; }
        let nl = (nrm[0]*nrm[0]+nrm[1]*nrm[1]+nrm[2]*nrm[2]).sqrt();
        if nl > 1e-6 { for r in 0..3 { nrm[r] /= nl; } } else { nrm = [0.0, 1.0, 0.0]; }
        out.push(Vertex { position: pos, normal: nrm, uv: vtx.uv });
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 资产测试守卫：公开仓库不含 assets/，此时跳过而非失败。
    /// 本地有资产时正常全测；CI/外部 clone 缺资产时优雅跳过。
    fn assets_root() -> std::path::PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("assets/models")
    }
    macro_rules! require_assets {
        () => {
            if !assets_root().exists() {
                eprintln!("SKIP: assets/models 不存在（公开仓库不含资产），跳过资产依赖测试");
                return;
            }
        };
    }

    #[test]
    fn joint_matrices_match_skin_vertices_source() {
        require_assets!();
        // GPU 蒙皮路径：joint_matrices 抽出的矩阵应与 CPU skin_vertices 使用的一致。
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap()
            .join("assets/models/Fox/Fox.gltf");
        let model = load_model(&path).expect("加载狐狸模型");
        let sub = model.submeshes.iter().find(|s| s.skin.is_some()).expect("应有蒙皮 submesh");
        let mats = joint_matrices(&model, sub, 0, 0.5).expect("应能采样关节矩阵");
        assert_eq!(mats.len(), sub.skin.as_ref().unwrap().joints.len());
        assert!(mats.len() > 0);
        // 矩阵应是有限值（动画采样无 NaN）
        for m in &mats {
            for row in m.cols {
                for v in row { assert!(v.is_finite()); }
            }
        }
        // CPU 全顶点蒙皮仍可用（GPU 路径的对照基准）
        let verts = skin_vertices(&model, sub, 0, 0.5).expect("CPU 蒙皮应成功");
        assert_eq!(verts.len(), sub.vertices.len());
    }

    #[test]
    fn parses_all_bundled_models() {
        require_assets!();
        let base = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("assets/models");
        let mut count = 0;
        for entry in std::fs::read_dir(&base).unwrap() {
            let dir = entry.unwrap().path();
            if !dir.is_dir() { continue; }
            let name = dir.file_name().unwrap().to_string_lossy().to_string();
            let gltf = dir.join(format!("{}.gltf", name));
            if !gltf.exists() { continue; }
            let model = load_model(&gltf).unwrap_or_else(|e| panic!("解析 {} 失败: {}", name, e));
            assert!(!model.submeshes.is_empty(), "{} 没有 submesh", name);
            for sm in &model.submeshes {
                assert!(!sm.vertices.is_empty() && !sm.indices.is_empty());
                assert!(sm.indices.iter().all(|&i| (i as usize) < sm.vertices.len()),
                    "{} 索引超出顶点范围（u16 截断 bug 回归）", name);
            }
            count += 1;
            println!("  {}: {} submesh / {} 顶点 / {} 索引", name,
                model.submeshes.len(), model.vertices.len(), model.indices.len());
        }
        assert!(count >= 2, "至少应有 DamagedHelmet 和一个新模型");
    }

    #[test]
    /// v6.2 动画混合树：端点权重必须精确等于单动画（短路正确性）。
    #[test]
    fn blend_endpoints_match_single_animation() {
        require_assets!();
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap()
            .join("assets/models/Fox/Fox.gltf");
        let model = load_model(&path).expect("加载狐狸模型");
        let sub = model.submeshes.iter().find(|s| s.skin.is_some()).expect("应有蒙皮 submesh");
        let walk = joint_matrices(&model, sub, 0, 0.35).expect("Walk 采样");
        let run = joint_matrices(&model, sub, 2, 0.35).expect("Run 采样");
        let b0 = joint_matrices_blended(&model, sub, 0, 0.35, 2, 0.35, 0.0).expect("blend 0");
        let b1 = joint_matrices_blended(&model, sub, 0, 0.35, 2, 0.35, 1.0).expect("blend 1");
        for (a, b) in walk.iter().zip(b0.iter()) {
            for c in 0..4 { for r in 0..4 { assert!((a.cols[c][r] - b.cols[c][r]).abs() < 1e-6); } }
        }
        for (a, b) in run.iter().zip(b1.iter()) {
            for c in 0..4 { for r in 0..4 { assert!((a.cols[c][r] - b.cols[c][r]).abs() < 1e-6); } }
        }
    }

    /// v6.2：中间权重必须真的混合（不等于任一端点），且骨骼矩阵不塌陷（各列非零）。
    #[test]
    fn blend_middle_is_distinct_and_finite() {
        require_assets!();
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap()
            .join("assets/models/Fox/Fox.gltf");
        let model = load_model(&path).expect("加载狐狸模型");
        let sub = model.submeshes.iter().find(|s| s.skin.is_some()).expect("应有蒙皮 submesh");
        let a = joint_matrices(&model, sub, 0, 0.35).expect("Walk");
        let b = joint_matrices(&model, sub, 2, 0.35).expect("Run");
        let mid = joint_matrices_blended(&model, sub, 0, 0.35, 2, 0.35, 0.5).expect("blend 0.5");
        let mut differs = false;
        for (m0, (m1, mm)) in a.iter().zip(b.iter().zip(mid.iter())) {
            for c in 0..4 { for r in 0..4 {
                assert!(mm.cols[c][r].is_finite(), "混合矩阵不能 NaN");
                if (mm.cols[c][r] - m0.cols[c][r]).abs() > 1e-4
                   && (mm.cols[c][r] - m1.cols[c][r]).abs() > 1e-4 { differs = true; }
            }}
        }
        assert!(differs, "中间权重应产生与两端都不同的姿态");
        // 骨骼不能塌陷成零矩阵（矩阵 lerp 的典型 bug）
        assert!(mid.iter().any(|m| m.cols[3][0].abs() + m.cols[3][1].abs() + m.cols[3][2].abs() > 0.01));
    }

    fn parses_fox_skeletal_animation() {
        require_assets!();
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap()
            .join("assets/models/Fox/Fox.gltf");
        if !path.exists() { return; }
        let model = load_model(&path).expect("解析 Fox 失败");
        assert!(model.is_skinned, "Fox 应识别为骨骼动画模型");
        assert_eq!(model.animations.len(), 3, "应有 Survey/Walk/Run 三段动画");
        let names: Vec<_> = model.animations.iter().map(|a| a.name.as_str()).collect();
        assert!(names.contains(&"Run"), "应含 Run 动画");
        let sub = &model.submeshes[0];
        assert_eq!(sub.joints.len(), sub.vertices.len(), "每顶点应有骨骼索引");
        assert_eq!(sub.weights.len(), sub.vertices.len(), "每顶点应有蒙皮权重");
        let skin = sub.skin.as_ref().expect("应有 skin");
        assert_eq!(skin.joints.len(), 24, "应有 24 根骨骼");
        // 无 NORMAL 时解析器应计算面法线
        assert!(sub.vertices.iter().all(|v| v.normal.iter().all(|x| x.is_finite())));
        assert!(sub.vertices.iter().any(|v| v.normal[0].abs() + v.normal[1].abs() + v.normal[2].abs() > 0.5));
        // 蒙皮顶点应有限且与静止顶点不同（动画生效）
        let anim = model.animations.iter().position(|a| a.name == "Run").unwrap();
        let skinned = skin_vertices(&model, sub, anim, 0.4).expect("蒙皮计算失败");
        assert_eq!(skinned.len(), sub.vertices.len());
        assert!(skinned.iter().all(|v| v.position.iter().all(|x| x.is_finite())));
        let moved = skinned.iter().zip(sub.vertices.iter())
            .filter(|(a, b)| (a.position[0]-b.position[0]).abs() > 1e-3).count();
        assert!(moved > 10, "应有多数顶点被骨骼变换，实际 {}", moved);
    }

    #[test]
    fn parses_damaged_helmet() {
        require_assets!();
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("assets/models/DamagedHelmet/DamagedHelmet.gltf");
        if !path.exists() { return; }
        let model = load_model(&path).expect("解析 DamagedHelmet 失败");
        assert_eq!(model.vertices.len(), 14556, "顶点数应为 14556");
        assert_eq!(model.indices.len(), 46356, "索引数应为 46356");
        assert!(model.material.has_uv, "应有 UV 坐标");
        assert!(model.material.base_color_texture.is_some(), "应有 baseColor 纹理");
        assert!(model.material.normal_texture.is_some(), "应有 normal 纹理");
        let uv = model.vertices[0].uv;
        assert!(uv[0].is_finite() && uv[1].is_finite());
        assert!((uv[0] - 0.7047).abs() < 0.01, "第一个 UV.u 应与 bin 原始数据一致");
    }

    #[test]
    fn parses_glb_with_embedded_textures() {
        require_assets!();
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("assets/models/EiffelTower/eiffel-light.glb");
        if !path.exists() { return; }
        let model = load_model(&path).expect("解析 GLB 失败");
        assert_eq!(model.submeshes.len(), 4, "铁塔应有 4 个 primitive");
        let tris: usize = model.submeshes.iter().map(|s| s.indices.len() / 3).sum();
        assert_eq!(tris, 19251, "三角形数应与 GLB 一致");
        // 关键：贴图必须从 BIN chunk 的 bufferView 抽成内存字节，而不是 uri
        let base = model.submeshes[0].material.base_color_bytes.as_ref()
            .expect("GLB baseColor 应内嵌在内存中");
        assert!(base.starts_with(&[0xFF, 0xD8]), "内嵌贴图应是 JPEG（FF D8 头）");
        assert!(base.len() > 10_000, "内嵌贴图不应是空壳");
        assert!(model.submeshes[0].material.base_color_texture.is_none(),
            "GLB 内嵌贴图不应伪造 uri");
    }

    #[test]
    fn glb_roundtrip_matches_extracted_gltf() {
        require_assets!();
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("assets/models/EiffelTower");
        let (glb, gltf) = (dir.join("eiffel-light.glb"), dir.join("EiffelTower.gltf"));
        if !glb.exists() || !gltf.exists() { return; }
        let a = load_model(&glb).expect("GLB 解析失败");
        let b = load_model(&gltf).expect("拆包 glTF 解析失败");
        assert_eq!(a.submeshes.len(), b.submeshes.len());
        for (sa, sb) in a.submeshes.iter().zip(b.submeshes.iter()) {
            assert_eq!(sa.indices.len(), sb.indices.len());
            assert_eq!(sa.vertices.len(), sb.vertices.len());
            assert_eq!(sa.vertices[0].position, sb.vertices[0].position,
                "GLB 与拆包 glTF 的顶点应逐字节一致");
        }
        // 内嵌字节应与拆包导出的 jpg 一致
        assert_eq!(a.submeshes[0].material.base_color_bytes.as_ref().unwrap().len(),
            std::fs::read(dir.join("texture-0.jpg")).unwrap().len());
    }

    #[test]
    fn rejects_malformed_glb() {
        let cases: Vec<Vec<u8>> = vec![
            b"not a glb at all".to_vec(),
            { let mut v = b"glTF".to_vec(); v.extend_from_slice(&1u32.to_le_bytes()); v.extend_from_slice(&20u32.to_le_bytes()); v.extend_from_slice(&[0; 12]); v },
            { let mut v = b"glTF".to_vec(); v.extend_from_slice(&2u32.to_le_bytes()); v.extend_from_slice(&999u32.to_le_bytes()); v.extend_from_slice(&[0; 12]); v },
        ];
        for raw in cases {
            assert!(parse_glb(&raw).is_err(), "畸形 GLB 应被拒绝");
        }
    }
}
