import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from chatroom.config import Config
from chatroom.room import Room


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(Path(__file__).resolve().parents[1] / "room.toml")
        self.transcript = io.StringIO()
        self.config.research_enabled = False
        self.public = Room(self.config, Path("."), self.transcript, lambda event: None)
        self.public.initialize()

    def test_retry_when_thinking_consumes_reply_budget(self):
        budgets = []

        def generate(url, timeout, payload):
            budgets.append(payload["options"]["num_predict"])
            if len(budgets) == 1:
                yield {"thinking": "Analyzing the question."}
            else:
                yield {"content": "Can we explain the gross margin decline?"}

        with patch("chatroom.room.stream_chat", generate):
            self.public.speak(self.config.agents[0], turn=1)
        self.assertEqual(len(budgets), 2)
        self.assertGreater(budgets[1], budgets[0])
        self.assertEqual(self.public.history[-1]["speaker"], self.config.agents[0].id)
        self.assertNotIn("Analyzing the question", self.transcript.getvalue())

    def test_private_replies_use_and_update_only_the_private_history(self):
        agent = self.config.agents[1]
        private = Room(self.config, Path("."), self.transcript, lambda event: None,
                       thread=agent.id, lock=self.public.lock)
        private.intervene("Remember this private message.")

        def generate(url, timeout, payload):
            self.assertIn("Remember this private message.", payload["messages"][1]["content"])
            self.assertNotIn(self.config.task, payload["messages"][1]["content"])
            yield {"content": "Private reply."}

        with patch("chatroom.room.stream_chat", generate):
            private.speak(agent, turn=1)
        self.assertEqual(private.history[-1]["text"], "Private reply.")
        self.assertEqual(len(self.public.history), 1)
        self.assertNotIn("private message", self.public.prompt(agent)[1]["content"])
        self.assertEqual(json.loads(self.transcript.getvalue().splitlines()[-1])["thread"], agent.id)

    def test_agents_generate_concurrently_then_receive_previous_round(self):
        from threading import Barrier

        self.config.max_messages = 2 * len(self.config.agents) - 1
        first_round = Barrier(len(self.config.agents))

        def generate(url, timeout, payload):
            instructions = payload["messages"][0]["content"]
            history = json.loads(payload["messages"][1]["content"])
            agent = next(agent for agent in self.config.agents
                         if f"agent ID {agent.id}," in instructions)
            if len(history) == 1:
                first_round.wait(timeout=2)
                yield {"content": f"First reply from {agent.id}."}
            else:
                self.assertTrue({agent.id for agent in self.config.agents}
                                <= {message["speaker"] for message in history})
                yield {"content": f"Second reply from {agent.id}."}

        with patch("chatroom.room.stream_chat", generate):
            self.assertEqual(self.public.run(), "Message limit reached.")
        self.assertEqual(len(self.public.history), 1 + self.config.max_messages)
