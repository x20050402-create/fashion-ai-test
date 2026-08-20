from dataclasses import dataclass


@dataclass(frozen=True)
class ShoeProfile:
    shoe_id: str
    shoe_name: str
    shoe_type: str
    shoe_color: str
    shoe_prompt: str
    shoe_lock: str

    def to_dict(self) -> dict[str, str]:
        return {
            "shoe_id": self.shoe_id,
            "shoe_name": self.shoe_name,
            "shoe_type": self.shoe_type,
            "shoe_color": self.shoe_color,
            "shoe_prompt": self.shoe_prompt,
            "shoe_lock": self.shoe_lock,
        }
