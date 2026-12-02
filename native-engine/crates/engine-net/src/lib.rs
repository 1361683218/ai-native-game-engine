//! 网络子系统（v7.6）——纯 stdlib UDP 状态同步，零外部依赖。
//!
//! 为什么不用 tokio/quinn：引擎是封闭、可预测架构；UDP + 固定 schema 足够
//! 做多人位置同步，且能在离屏/AI 自检里确定性回放（无异步运行时）。
//!
//! 协议：JSON over UDP，每条消息 {"room":"...","peer":"...","type":"state"|"join"|"leave",
//!                                  "pos":[x,y,z], "seq":n}
//! 每个 Peer 状态带时间戳，远端超时可剔除。

use std::collections::HashMap;
use std::net::{SocketAddr, UdpSocket};
use std::time::{Duration, Instant};

/// 一个远端 peer 的最新状态
#[derive(Clone, Debug)]
pub struct PeerState {
    pub id: String,
    pub pos: [f32; 3],
    pub seq: u64,
    pub last_seen: Instant,
    pub addr: SocketAddr,
}

/// UDP 房间：加入后广播自己的状态，收其它 peer 的状态。
pub struct Room {
    sock: UdpSocket,
    name: String,
    me: String,
    peers: HashMap<String, PeerState>,
    timeout: Duration,
}

impl Room {
    /// 绑定到端口加入房间（port=0 让 OS 分配）。本地测试用 127.0.0.1。
    pub fn join(name: impl Into<String>, me: impl Into<String>, port: u16) -> Result<Self, String> {
        let sock = UdpSocket::bind(("127.0.0.1", port))
            .map_err(|e| format!("UDP 绑定失败: {}", e))?;
        sock.set_read_timeout(Some(Duration::from_millis(10)))
            .map_err(|e| format!("设置超时失败: {}", e))?;
        Ok(Self {
            sock, name: name.into(), me: me.into(),
            peers: HashMap::new(), timeout: Duration::from_secs(5),
        })
    }

    pub fn name(&self) -> &str { &self.name }
    pub fn me(&self) -> &str { &self.me }
    pub fn addr(&self) -> Result<SocketAddr, String> {
        self.sock.local_addr().map_err(|e| e.to_string())
    }

    /// 广播本地状态。targets 是已知 peer 地址；为空时用广播地址。
    pub fn send_state(&self, pos: [f32; 3], seq: u64, targets: &[SocketAddr]) -> Result<(), String> {
        let msg = serde_json::json!({
            "room": self.name, "peer": self.me, "type": "state",
            "pos": pos, "seq": seq,
        }).to_string();
        if targets.is_empty() {
            self.sock.send_to(msg.as_bytes(), ("127.0.0.1", 9))
                .map_err(|e| format!("广播失败: {}", e))?; // port 9 = discard，测试上不真广播
        } else {
            for t in targets {
                let _ = self.sock.send_to(msg.as_bytes(), t);
            }
        }
        Ok(())
    }

    /// 非阻塞收包：把同房间的 state 消息存进 peers。返回本次收到几条。
    pub fn poll(&mut self) -> Result<usize, String> {
        let mut buf = [0u8; 2048];
        let mut n = 0;
        loop {
            match self.sock.recv_from(&mut buf) {
                Ok((len, addr)) => {
                    n += 1;
                    let Ok(v) = serde_json::from_slice::<serde_json::Value>(&buf[..len]) else { continue };
                    if v.get("room").and_then(|x| x.as_str()) != Some(self.name.as_str()) { continue; }
                    if v.get("type").and_then(|x| x.as_str()) != Some("state") { continue; }
                    let Some(id) = v.get("peer").and_then(|x| x.as_str()) else { continue };
                    if id == self.me { continue; }
                    let Some(p) = v.get("pos").and_then(|x| x.as_array()) else { continue; };
                    let get = |i: usize| p.get(i).and_then(|x| x.as_f64()).unwrap_or(0.0) as f32;
                    let seq = v.get("seq").and_then(|x| x.as_u64()).unwrap_or(0);
                    // 只接受更新的 seq（防乱序）
                    if let Some(old) = self.peers.get(id) {
                        if old.seq >= seq { continue; }
                    }
                    self.peers.insert(id.to_string(), PeerState {
                        id: id.to_string(), pos: [get(0), get(1), get(2)],
                        seq, last_seen: Instant::now(), addr,
                    });
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock
                       || e.kind() == std::io::ErrorKind::TimedOut => break,
                Err(e) => return Err(format!("收包失败: {}", e)),
            }
        }
        self.prune();
        Ok(n)
    }

    fn prune(&mut self) {
        self.peers.retain(|_, p| p.last_seen.elapsed() < self.timeout);
    }

    pub fn peer(&self, id: &str) -> Option<&PeerState> { self.peers.get(id) }
    pub fn peers(&self) -> Vec<&PeerState> {
        let mut v: Vec<_> = self.peers.values().collect();
        v.sort_by(|a, b| a.id.cmp(&b.id));
        v
    }
    pub fn peer_count(&self) -> usize { self.peers.len() }

    /// 给 AGX 用：把远端状态导出成 JSON 数组（写进 vars，AI 可读）
    pub fn snapshot(&self) -> serde_json::Value {
        serde_json::json!(self.peers().iter().map(|p| serde_json::json!({
            "id": p.id, "pos": p.pos, "seq": p.seq,
        })).collect::<Vec<_>>())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn two_peers_synchronize() {
        let mut a = Room::join("test-room", "alice", 0).unwrap();
        let mut b = Room::join("test-room", "bob", 0).unwrap();
        let ba = b.addr().unwrap();
        let aa = a.addr().unwrap();

        a.send_state([1.0, 2.0, 3.0], 1, &[ba]).unwrap();
        std::thread::sleep(Duration::from_millis(20));
        assert_eq!(b.poll().unwrap(), 1);
        let p = b.peer("alice").expect("bob 应看到 alice");
        assert_eq!(p.pos, [1.0, 2.0, 3.0]);

        b.send_state([4.0, 5.0, 6.0], 1, &[aa]).unwrap();
        std::thread::sleep(Duration::from_millis(20));
        assert_eq!(a.poll().unwrap(), 1);
        assert_eq!(a.peer("bob").unwrap().pos, [4.0, 5.0, 6.0]);
    }

    #[test]
    fn stale_peer_pruned() {
        let mut a = Room::join("stale-room", "alice", 0).unwrap();
        let mut b = Room::join("stale-room", "bob", 0).unwrap();
        a.send_state([0.0; 3], 1, &[b.addr().unwrap()]).unwrap();
        std::thread::sleep(Duration::from_millis(20));
        b.poll().unwrap();
        assert_eq!(b.peer_count(), 1);
        b.timeout = Duration::from_millis(5);
        std::thread::sleep(Duration::from_millis(15));
        b.poll().unwrap();
        assert_eq!(b.peer_count(), 0, "超时 peer 应被剔除");
    }

    #[test]
    fn ignore_other_rooms_and_stale_seq() {
        let mut a = Room::join("room-a", "alice", 0).unwrap();
        let mut b = Room::join("room-b", "bob", 0).unwrap();
        a.send_state([1.0; 3], 1, &[b.addr().unwrap()]).unwrap();
        std::thread::sleep(Duration::from_millis(20));
        b.poll().unwrap();
        assert_eq!(b.peer_count(), 0, "不同房间消息应忽略");

        let mut c = Room::join("room-a", "carol", 0).unwrap();
        a.send_state([1.0; 3], 5, &[c.addr().unwrap()]).unwrap();
        std::thread::sleep(Duration::from_millis(20));
        c.poll().unwrap();
        a.send_state([9.0; 3], 3, &[c.addr().unwrap()]).unwrap(); // 旧 seq
        std::thread::sleep(Duration::from_millis(20));
        c.poll().unwrap();
        assert_eq!(c.peer("alice").unwrap().pos, [1.0; 3], "旧 seq 不应覆盖");
    }
}
