//! 固定时间步引擎，与 Python 版 engine.py 对应。

use crate::platformer::{self, Inputs};
use crate::state::World;

pub struct Engine {
    pub seed: i64,
    pub world: World,
}

impl Engine {
    pub fn new(seed: i64) -> Self {
        let mut world = World::new(seed);
        platformer::build_level(&mut world);
        Self { seed, world }
    }

    pub fn step(&mut self, inputs: Inputs) {
        platformer::step(&mut self.world, inputs);
    }

    pub fn run(&mut self, ticks: i64, inputs_fn: impl Fn(&World) -> Inputs) {
        for _ in 0..ticks {
            if self.world.status != "running" {
                break;
            }
            let inputs = inputs_fn(&self.world);
            self.step(inputs);
        }
    }

    pub fn state_hash(&self) -> String {
        self.world.state_hash()
    }
}
