{
  "version": 2,
  "name": "tower-story",
  "meta": {
    "goal": "地标从夜到昼的品牌片",
    "source": "user brief",
    "confidence": 0.9,
    "rationale": "夜景建立氛围，白天展示细节",
    "constraints": ["不用付费资产"]
  },
  "base": {
    "subject": "eiffel-tower",
    "intent": {"height": 33, "fill": 0.8},
    "constraints": {"quality": "draft"}
  },
  "variants": {
    "night-hero": {
      "extends": "base",
      "intent": {"mood": "夜景", "shot": "主角"}
    },
    "day-closeup": {
      "extends": "night-hero",
      "intent": {"mood": "白天", "shot": "特写"}
    }
  },
  "timeline": [
    {"variant": "night-hero", "duration": 3.0, "transition": "fade"},
    {"variant": "day-closeup", "duration": 2.5}
  ],
  "graph": {
    "entities": [
      {"id": "tower", "ref": "subject", "role": "hero"},
      {"id": "plaza", "shape": "plane", "position": [0, -0.5, 0], "size": 200, "role": "ground"}
    ],
    "relations": [
      {"type": "supports", "a": "plaza", "b": "tower"}
    ],
    "constraints": [
      {"type": "look_at", "target": "plaza"},
      {"type": "keep_in_frame"}
    ]
  }
}
