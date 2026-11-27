//! glTF 2.0 解析器 —— 从零实现，不依赖 gltf crate。
//! 只解析引擎需要的子集：POSITION/NORMAL/TEXCOORD_0 + 索引 + PBR 材质纹理 + 节点变换。
//! 支持 DamagedHelmet 这类标准 glTF 2.0 资产。

use crate::geometry::Vertex;
use crate::math::Mat4;
use serde_json::Value;
use std::path::Path;

#[allow(dead_code)] // 预留：AO/emissive/因子后续接入 shader
#[derive(Clone, Debug)]
pub struct ModelMaterial {
    pub base_color_texture: Option<String>,   // 图片文件名
    pub metallic_roughness_texture: Option<String>,
    pub normal_texture: Option<String>,
    pub ao_texture: Option<String>,
    pub emissive_texture: Option<String>,
    pub base_color_factor: [f32; 4],
    pub metallic_factor: f32,
    pub roughness_factor: f32,
    pub has_uv: bool,
}

#[derive(Clone, Debug)]
pub struct Model {
    pub name: String,
    pub vertices: Vec<Vertex>,
    pub indices: Vec<u32>,     // u16/u32 统一升为 u32：支持 >65535 顶点的高模（SciFiHelmet 等）
    pub transform: Mat4,       // 节点变换（含 glTF→引擎坐标）
    pub material: ModelMaterial,
}

/// 从 .gltf 文件加载模型（同目录找 .bin 和图片）
pub fn load_model(gltf_path: &Path) -> Result<Model, String> {
    let text = std::fs::read_to_string(gltf_path)
        .map_err(|e| format!("读取 glTF 失败 {}: {}", gltf_path.display(), e))?;
    let root: Value = serde_json::from_str(&text)
        .map_err(|e| format!("解析 glTF JSON 失败: {}", e))?;
    let base = gltf_path.parent().unwrap_or(Path::new("."));

    // 1. 读取 buffer（只支持第一个，DamagedHelmet 够用）
    let buffer_uri = root.get("buffers").and_then(Value::as_array)
        .and_then(|a| a.first())
        .and_then(|b| b.get("uri").and_then(Value::as_str))
        .ok_or("glTF 缺少 buffer uri")?;
    let bin = std::fs::read(base.join(buffer_uri))
        .map_err(|e| format!("读取 bin 失败 {}: {}", buffer_uri, e))?;

    let accessors = root.get("accessors").and_then(Value::as_array)
        .ok_or("glTF 缺少 accessors")?;
    let views = root.get("bufferViews").and_then(Value::as_array)
        .ok_or("glTF 缺少 bufferViews")?;

    // 2. 找第一个 mesh 的第一 primitive
    let prim = root.get("meshes").and_then(Value::as_array)
        .and_then(|a| a.first())
        .and_then(|m| m.get("primitives").and_then(Value::as_array))
        .and_then(|a| a.first())
        .ok_or("glTF 缺少 mesh primitive")?;
    let attrs = prim.get("attributes").and_then(Value::as_object)
        .ok_or("primitive 缺少 attributes")?;

    let pos_idx = attrs.get("POSITION").and_then(Value::as_u64).ok_or("缺少 POSITION")? as usize;
    let nrm_idx = attrs.get("NORMAL").and_then(Value::as_u64).ok_or("缺少 NORMAL")? as usize;
    let uv_idx = attrs.get("TEXCOORD_0").and_then(Value::as_u64);
    let idx_idx = prim.get("indices").and_then(Value::as_u64).ok_or("缺少 indices")? as usize;

    let positions = read_accessor_vec3(accessors, views, &bin, pos_idx)?;
    let normals = read_accessor_vec3(accessors, views, &bin, nrm_idx)?;
    let uvs = match uv_idx {
        Some(i) => read_accessor_vec2(accessors, views, &bin, i as usize)?,
        None => vec![[0.0, 0.0]; positions.len()],
    };
    let indices = read_accessor_indices(accessors, views, &bin, idx_idx)?;

    if positions.len() != normals.len() || positions.len() != uvs.len() {
        return Err(format!("顶点属性数量不一致: pos={} nrm={} uv={}",
            positions.len(), normals.len(), uvs.len()));
    }
    let vertices: Vec<Vertex> = positions.iter().zip(normals.iter()).zip(uvs.iter())
        .map(|((p, n), uv)| Vertex { position: *p, normal: *n, uv: *uv })
        .collect();

    // 3. 材质与纹理
    let empty: Vec<Value> = Vec::new();
    let images = root.get("images").and_then(Value::as_array).unwrap_or(&empty);
    let textures = root.get("textures").and_then(Value::as_array).unwrap_or(&empty);
    let mat_idx = prim.get("material").and_then(Value::as_u64).unwrap_or(0) as usize;
    let material = root.get("materials").and_then(Value::as_array)
        .and_then(|a| a.get(mat_idx));

    let pbr = material.and_then(|m| m.get("pbrMetallicRoughness"));

    let texture_uri = |slot: &str| -> Option<String> {
        // pbrMetallicRoughness 里的纹理（baseColor/metallicRoughness）
        // 与 material 顶层的纹理（normal/occlusion/emissive）都要查
        let tex = pbr.and_then(|p| p.get(slot)).and_then(Value::as_object)
            .or_else(|| material.and_then(|m| m.get(slot)).and_then(Value::as_object))?;
        let tex_i = tex.get("index").and_then(Value::as_u64)? as usize;
        let texture = textures.get(tex_i)?;
        let img_i = texture.get("source").and_then(Value::as_u64)? as usize;
        images.get(img_i)?
            .get("uri").and_then(Value::as_str)
            .map(str::to_string)
    };
    let base_factor = pbr.and_then(|p| p.get("baseColorFactor")).and_then(Value::as_array)
        .map(|a| [
            a.get(0).and_then(Value::as_f64).unwrap_or(1.0) as f32,
            a.get(1).and_then(Value::as_f64).unwrap_or(1.0) as f32,
            a.get(2).and_then(Value::as_f64).unwrap_or(1.0) as f32,
            a.get(3).and_then(Value::as_f64).unwrap_or(1.0) as f32,
        ]).unwrap_or([1.0; 4]);

    let mat = ModelMaterial {
        base_color_texture: texture_uri("baseColorTexture"),
        metallic_roughness_texture: texture_uri("metallicRoughnessTexture"),
        normal_texture: texture_uri("normalTexture"),
        ao_texture: texture_uri("occlusionTexture"),
        emissive_texture: texture_uri("emissiveTexture"),
        base_color_factor: base_factor,
        metallic_factor: pbr.and_then(|p| p.get("metallicFactor")).and_then(Value::as_f64).unwrap_or(1.0) as f32,
        roughness_factor: pbr.and_then(|p| p.get("roughnessFactor")).and_then(Value::as_f64).unwrap_or(1.0) as f32,
        has_uv: uv_idx.is_some(),
    };

    // 4. 节点变换（四元数旋转）
    let mut transform = Mat4::identity();
    if let Some(nodes) = root.get("nodes").and_then(Value::as_array) {
        if let Some(node) = nodes.first() {
            if let Some(q) = node.get("rotation").and_then(Value::as_array) {
                if q.len() == 4 {
                    let x = q[0].as_f64().unwrap_or(0.0) as f32;
                    let y = q[1].as_f64().unwrap_or(0.0) as f32;
                    let z = q[2].as_f64().unwrap_or(0.0) as f32;
                    let w = q[3].as_f64().unwrap_or(1.0) as f32;
                    transform = quat_to_mat4(x, y, z, w);
                }
            }
            if let Some(s) = node.get("scale").and_then(Value::as_array) {
                let sx = s.get(0).and_then(Value::as_f64).unwrap_or(1.0) as f32;
                let sy = s.get(1).and_then(Value::as_f64).unwrap_or(1.0) as f32;
                let sz = s.get(2).and_then(Value::as_f64).unwrap_or(1.0) as f32;
                for c in 0..3 {
                    transform.cols[c][0] *= sx;
                    transform.cols[c][1] *= sy;
                    transform.cols[c][2] *= sz;
                }
            }
        }
    }

    Ok(Model {
        name: gltf_path.file_stem().and_then(|s| s.to_str()).unwrap_or("model").to_string(),
        vertices, indices, transform, material: mat,
    })
}

/// 四元数 → 旋转矩阵（列主序）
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
        5121 => Ok(1), // UBYTE
        5123 => Ok(2), // USHORT
        5125 => Ok(4), // UINT
        5126 => Ok(4), // FLOAT
        _ => Err(format!("不支持的 componentType {}", ct)),
    }
}

fn num_components(ty: &str) -> Result<usize, String> {
    match ty {
        "SCALAR" => Ok(1), "VEC2" => Ok(2), "VEC3" => Ok(3), "VEC4" => Ok(4),
        _ => Err(format!("不支持的 accessor type {}", ty)),
    }
}

/// 读取 accessor 的原始数据为 f32 数组（每个元素 num_components 个 f32）
fn read_accessor(accessors: &[Value], views: &[Value], bin: &[u8], idx: usize) -> Result<(Vec<f32>, usize), String> {
    let acc = accessors.get(idx).ok_or(format!("accessor {} 不存在", idx))?;
    let comp_type = acc.get("componentType").and_then(Value::as_u64).ok_or("accessor 缺 componentType")?;
    let ty = acc.get("type").and_then(Value::as_str).ok_or("accessor 缺 type")?;
    let count = acc.get("count").and_then(Value::as_u64).ok_or("accessor 缺 count")? as usize;
    let nc = num_components(ty)?;
    let cs = component_size(comp_type)?;

    let view_idx = acc.get("bufferView").and_then(Value::as_u64).ok_or("accessor 缺 bufferView")? as usize;
    let view = views.get(view_idx).ok_or(format!("bufferView {} 不存在", view_idx))?;
    let base_off = view.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let stride = view.get("byteStride").and_then(Value::as_u64)
        .map(|s| s as usize).unwrap_or(nc * cs);
    let acc_off = acc.get("byteOffset").and_then(Value::as_u64).unwrap_or(0) as usize;

    let mut out = Vec::with_capacity(count * nc);
    for i in 0..count {
        let off = base_off + acc_off + i * stride;
        for c in 0..nc {
            let p = off + c * cs;
            if p + cs > bin.len() {
                return Err(format!("accessor {} 越界: offset {}", idx, p));
            }
            let v = match comp_type {
                5126 => f32::from_le_bytes([bin[p], bin[p+1], bin[p+2], bin[p+3]]),
                5123 => u16::from_le_bytes([bin[p], bin[p+1]]) as f32,
                5121 => bin[p] as f32,
                5125 => u32::from_le_bytes([bin[p], bin[p+1], bin[p+2], bin[p+3]]) as f32,
                _ => unreachable!(),
            };
            out.push(v);
        }
    }
    Ok((out, nc))
}

fn read_accessor_vec3(accessors: &[Value], views: &[Value], bin: &[u8], idx: usize) -> Result<Vec<[f32; 3]>, String> {
    let (data, nc) = read_accessor(accessors, views, bin, idx)?;
    if nc != 3 { return Err(format!("accessor {} 不是 VEC3", idx)); }
    Ok(data.chunks(3).map(|c| [c[0], c[1], c[2]]).collect())
}

fn read_accessor_vec2(accessors: &[Value], views: &[Value], bin: &[u8], idx: usize) -> Result<Vec<[f32; 2]>, String> {
    let (data, nc) = read_accessor(accessors, views, bin, idx)?;
    if nc != 2 { return Err(format!("accessor {} 不是 VEC2", idx)); }
    Ok(data.chunks(2).map(|c| [c[0], c[1]]).collect())
}

/// 索引统一读成 u32：直接按 componentType 取原始整数，避免先转 f32 再截断造成大索引溢出。
/// 支持 UBYTE(5121)/USHORT(5123)/UINT(5125) 三种 glTF 索引格式。
fn read_accessor_indices(accessors: &[Value], views: &[Value], bin: &[u8], idx: usize) -> Result<Vec<u32>, String> {
    let acc = accessors.get(idx).ok_or(format!("accessor {} 不存在", idx))?;
    if acc.get("type").and_then(Value::as_str) != Some("SCALAR") {
        return Err(format!("accessor {} 索引不是 SCALAR", idx));
    }
    let comp_type = acc.get("componentType").and_then(Value::as_u64).ok_or("索引缺 componentType")?;
    let count = acc.get("count").and_then(Value::as_u64).ok_or("索引缺 count")? as usize;
    let view_idx = acc.get("bufferView").and_then(Value::as_u64).ok_or("索引缺 bufferView")? as usize;
    let view = views.get(view_idx).ok_or("索引 bufferView 越界")?;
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
            assert!(!model.vertices.is_empty(), "{} 没有顶点", name);
            assert!(!model.indices.is_empty(), "{} 没有索引", name);
            assert!(model.indices.iter().all(|&i| (i as usize) < model.vertices.len()),
                "{} 索引超出顶点范围（u16 截断 bug 回归）", name);
            count += 1;
            println!("  {}: {} 顶点 / {} 索引 / {} 纹理", name,
                model.vertices.len(), model.indices.len(),
                [&model.material.base_color_texture, &model.material.normal_texture,
                 &model.material.metallic_roughness_texture].iter().filter(|x| x.is_some()).count());
        }
        assert!(count >= 2, "至少应有 DamagedHelmet 和一个新模型");
    }

    #[test]
    fn parses_damaged_helmet() {
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("assets/models/DamagedHelmet/DamagedHelmet.gltf");
        if !path.exists() { return; } // 资产未下载时跳过
        let model = load_model(&path).expect("解析 DamagedHelmet 失败");
        assert_eq!(model.vertices.len(), 14556, "顶点数应为 14556");
        assert_eq!(model.indices.len(), 46356, "索引数应为 46356");
        assert!(model.material.has_uv, "应有 UV 坐标");
        assert!(model.material.base_color_texture.is_some(), "应有 baseColor 纹理");
        assert!(model.material.normal_texture.is_some(), "应有 normal 纹理");
        // UV 可超出 [0,1]（glTF 允许纹理 wrap），只需是有限数
        let uv = model.vertices[0].uv;
        assert!(uv[0].is_finite() && uv[1].is_finite());
        assert!((uv[0] - 0.7047).abs() < 0.01, "第一个 UV.u 应与 bin 原始数据一致");
    }
}
