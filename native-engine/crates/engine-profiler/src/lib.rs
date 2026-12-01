//! GPU Pass Profiler —— UE `stat gpu` 的缩小版。
//! 用 wgpu timestamp query 在 pass 边界打点，resolve 到 buffer 后异步读回，
//! 输出每个 pass 的真实 GPU 耗时（毫秒）。
//!
//! 所有 API 在 TIMESTAMP_QUERY 不可用时自动降级为空实现（零开销）。

use std::cell::RefCell;
use std::collections::HashMap;

/// pass 边界打点器。每个 pass 一对 timestamp（begin/end）。
pub struct GpuProfiler {
    pub query_set: wgpu::QuerySet,
    resolve_buffer: wgpu::Buffer,
    read_buffer: wgpu::Buffer,
    labels: RefCell<Vec<String>>,
    index: RefCell<HashMap<String, usize>>,
    period: f32,
    enabled: bool,
}

impl GpuProfiler {
    /// 若 adapter/device 不支持 timestamp query，返回 None（渲染照常，无 profiling）。
    pub fn new(device: &wgpu::Device, queue: &wgpu::Queue) -> Option<Self> {
        if !device.features().contains(wgpu::Features::TIMESTAMP_QUERY) { return None; }
        let query_set = device.create_query_set(&wgpu::QuerySetDescriptor {
            label: Some("GPU Profiler Queries"),
            ty: wgpu::QueryType::Timestamp,
            count: 128,  // 最多 64 个 pass（每 pass 2 个 timestamp）
        });
        let resolve_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("GPU Profiler Resolve"),
            size: 128 * 8,
            usage: wgpu::BufferUsages::QUERY_RESOLVE | wgpu::BufferUsages::COPY_SRC,
            mapped_at_creation: false,
        });
        let read_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("GPU Profiler Readback"),
            size: 128 * 8,
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        Some(Self {
            query_set, resolve_buffer, read_buffer,
            labels: RefCell::new(Vec::new()), index: RefCell::new(HashMap::new()),
            period: queue.get_timestamp_period(), enabled: true,
        })
    }

    /// 登记一个 pass 名，返回它的 query 起始索引（begin/end 两张）
    pub fn register(&self, label: &str) -> u32 {
        if let Some(&i) = self.index.borrow().get(label) { return (i * 2) as u32; }
        let mut labels = self.labels.borrow_mut();
        let i = labels.len();
        labels.push(label.to_string());
        self.index.borrow_mut().insert(label.to_string(), i);
        (i * 2) as u32
    }

    pub fn query_begin(&self, label: &str) -> Option<u32> {
        self.index.borrow().get(label).map(|&i| (i * 2) as u32)
    }
    pub fn query_end(&self, label: &str) -> Option<u32> {
        self.index.borrow().get(label).map(|&i| (i * 2 + 1) as u32)
    }

    /// 在 command encoder 里把 query 结果 resolve 到 readback buffer
    pub fn resolve(&self, encoder: &mut wgpu::CommandEncoder) {
        if !self.enabled || self.labels.borrow().is_empty() { return; }
        let n = (self.labels.borrow().len() * 2) as u32;
        encoder.resolve_query_set(&self.query_set, 0..n, &self.resolve_buffer, 0);
        encoder.copy_buffer_to_buffer(&self.resolve_buffer, 0, &self.read_buffer, 0, (n * 8) as u64);
    }

    /// 离屏模式：submit 后 map readback，打印每个 pass 的 GPU 时间
    pub fn report(&self, device: &wgpu::Device) {
        if !self.enabled || self.labels.borrow().is_empty() { return; }
        let n = self.labels.borrow().len() * 2;
        let (tx, rx) = std::sync::mpsc::channel();
        self.read_buffer.slice(..(n * 8) as u64).map_async(wgpu::MapMode::Read, move |r| { let _ = tx.send(r); });
        let _ = device.poll(wgpu::PollType::Wait { submission_index: None, timeout: None });
        if let Err(e) = rx.recv().expect("profiler callback 丢失") {
            eprintln!("profiler map 失败: {:?}", e);
            return;
        }
        let data = self.read_buffer.slice(..(n * 8) as u64).get_mapped_range()
            .expect("profiler get_mapped_range 失败");
        let ticks: &[u64] = bytemuck::cast_slice(&data);
        let labels = self.labels.borrow();
        let mut results: Vec<(&str, f32)> = labels.iter().enumerate().filter_map(|(i, label)| {
            let a = ticks[i * 2]; let b = ticks[i * 2 + 1];
            if b <= a { None } else { Some((label.as_str(), (b - a) as f32 * self.period / 1_000_000.0)) }
        }).collect();
        drop(data);
        self.read_buffer.unmap();
        results.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
        let total: f32 = results.iter().map(|x| x.1).sum();
        println!("\nGPU Pass Timings ({} passes, total {:.3} ms):", results.len(), total);
        for (label, ms) in &results {
            let pct = if total > 0.0 { ms / total * 100.0 } else { 0.0 };
            println!("  {:24} {:7.3} ms  {:5.1}%", label, ms, pct);
        }
        // 供脚本解析
        let json: Vec<String> = results.iter().map(|(l, m)| format!("{{\"pass\":\"{}\",\"ms\":{:.4}}}", l, m)).collect();
        println!("GPU_STATS_JSON:[{}]", json.join(","));
    }
}
