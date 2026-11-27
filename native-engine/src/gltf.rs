//! glTF 2.0 解析器 —— 从零实现，不依赖 gltf crate。
//! 支持节点层级 + 多 mesh + 多 primitive + 逐 primitive 材质（Sponza / VirtualCity 级别），
//! 同时保留单 mesh 模型的兼容视图（Model.vertices / indices）。
//!
//! 关键设计：每个 glTF primitive 输出一个 SubMesh，渲染器各分配一个 draw + uniform slot。

use crate::geometry::Vertex;
use crate::math::Mat4;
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
            base_color_factor: [1.0; 4], metallic_factor: 0.0, roughness_factor: 0.5,
            has_uv: false,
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
}

#[derive(Clone, Debug)]
pub struct Model {
    pub name: String,
    pub submeshes: Vec<SubMesh>,
    // ---- 兼容视图：第一个 submesh，老代码/测试直接用 ----
    pub vertices: Vec<Vertex>,
    pub indices: Vec<u32>,
    #[allow(dead_code)] // 兼容视图：submesh 自带 transform
    pub transform: Mat4,
    pub material: ModelMaterial,
}

/// 从 .gltf 文件加载模型（同目录找 .bin 和图片）
pub fn load_model(gltf_path: &Path) -> Result<Model, String> {
    let text = std::fs::read_to_string(gltf_path)
        .map_err(|e| format!("读取 glTF 失败 {}: {}", gltf_path.display(), e))?;
    let root: Value = serde_json::from_str(&text)
        .map_err(|e| format!("解析 glTF JSON 失败: {}", e))?;
    let base = gltf_path.parent().unwrap_or(Path::new("."));

    // 1. 所有 buffer（大场景会有多个 .bin）
    let empty: Vec<Value> = Vec::new();
    let mut buffers: Vec<Vec<u8>> = Vec::new();
    for b in root.get("buffers").and_then(Value::as_array).unwrap_or(&empty) {
        let uri = b.get("uri").and_then(Value::as_str).unwrap_or("");
        let data = if let Some(encoded) = uri.strip_prefix("data:application/octet-stream;base64,") {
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

    // 2. 材质表（含纹理 URI）
    let materials: Vec<ModelMaterial> = root.get("materials").and_then(Value::as_array)
        .map(|arr| arr.iter().map(|m| {
            let pbr = m.get("pbrMetallicRoughness");
            let mut mm = parse_material(m);
            let texture_uri = |slot: &str| -> Option<String> {
                let tex = pbr.and_then(|p| p.get(slot)).and_then(Value::as_object)
                    .or_else(|| m.get(slot).and_then(Value::as_object))?;
                let tex_i = tex.get("index").and_then(Value::as_u64)? as usize;
                let texture = textures?.get(tex_i)?;
                let img_i = texture.get("source").and_then(Value::as_u64)? as usize;
                images?.get(img_i)?.get("uri").and_then(Value::as_str).map(str::to_string)
            };
            mm.base_color_texture = texture_uri("baseColorTexture");
            mm.metallic_roughness_texture = texture_uri("metallicRoughnessTexture");
            mm.normal_texture = texture_uri("normalTexture");
            mm.ao_texture = texture_uri("occlusionTexture");
            mm.emissive_texture = texture_uri("emissiveTexture");
            mm
        }).collect())
        .unwrap_or_default();

    // 3. 遍历场景节点层级，累计变换；每个 primitive 生成一个 submesh
    let mesh_values = root.get("meshes").and_then(Value::as_array);
    let node_values = root.get("nodes").and_then(Value::as_array);
    let mut submeshes: Vec<SubMesh> = Vec::new();

    fn visit_node(
        node_idx: usize, parent: Mat4, out: &mut Vec<SubMesh>,
        node_values: Option<&Vec<Value>>, mesh_values: Option<&Vec<Value>>,
        accessors: &[Value], views: &[Value], buffers: &[Vec<u8>], materials: &[ModelMaterial],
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
                        Ok((vertices, indices, has_uv)) => {
                            if vertices.is_empty() || indices.is_empty() { continue; }
                            if let Some(&bad) = indices.iter().find(|&&i| i as usize >= vertices.len()) {
                                return Err(format!("primitive {}/{} 索引 {} 越界（顶点 {}）", mesh_idx, pi, bad, vertices.len()));
                            }
                            let mat_idx = prim.get("material").and_then(Value::as_u64).unwrap_or(0) as usize;
                            let mut material = materials.get(mat_idx).cloned().unwrap_or_default();
                            material.has_uv = has_uv;
                            out.push(SubMesh { vertices, indices, transform: world, material });
                        }
                        Err(e) => eprintln!("跳过 primitive {}/{}: {}", mesh_idx, pi, e),
                    }
                }
            }
        }
        if let Some(children) = node.get("children").and_then(Value::as_array) {
            for c in children.iter().filter_map(Value::as_u64) {
                visit_node(c as usize, world, out, node_values, mesh_values, accessors, views, buffers, materials)?;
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
            node_values, mesh_values, accessors, views, &buffers, &materials)?;
    }
    if submeshes.is_empty() { return Err("glTF 没有可渲染的 primitive".to_string()); }

    let compat = submeshes[0].clone(); // 先克隆兼容视图，避免借用与 move 冲突
    Ok(Model {
        name: gltf_path.file_stem().and_then(|s| s.to_str()).unwrap_or("model").to_string(),
        submeshes,
        vertices: compat.vertices,
        indices: compat.indices,
        transform: compat.transform,
        material: compat.material,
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

fn parse_primitive(
    prim: &Value, accessors: &[Value], views: &[Value], buffers: &[Vec<u8>],
) -> Result<(Vec<Vertex>, Vec<u32>, bool), String> {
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
    Ok((vertices, indices, uv_i.is_some()))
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_all_bundled_models() {
        let base = Path::new(env!("CARGO_MANIFEST_DIR")).join("assets/models");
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
    fn parses_damaged_helmet() {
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
}
