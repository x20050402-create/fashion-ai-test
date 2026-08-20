import unittest
from unittest.mock import patch

from backend import main
from backend.image_storage import build_tos_object_key


class TosUploadWorkerTest(unittest.TestCase):
    def test_tos_upload_worker_count_uses_default_production_value(self) -> None:
        self.assertEqual(main.DEFAULT_TOS_UPLOAD_WORKERS, 2)
        self.assertEqual(main.TOS_PARALLEL_UPLOAD_WORKERS, 2)

    def test_tos_upload_workers_env_defaults_to_two_when_unset(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(main._get_tos_upload_workers(), 2)

    def test_tos_upload_workers_env_accepts_valid_values(self) -> None:
        for value, expected in (("1", 1), ("2", 2), ("4", 4)):
            with self.subTest(value=value), patch.dict("os.environ", {"TOS_UPLOAD_WORKERS": value}, clear=False):
                self.assertEqual(main._get_tos_upload_workers(), expected)

    def test_tos_upload_workers_env_falls_back_for_invalid_values(self) -> None:
        for value in ("0", "5", "not-a-number"):
            with self.subTest(value=value), patch.dict("os.environ", {"TOS_UPLOAD_WORKERS": value}, clear=False):
                self.assertEqual(main._get_tos_upload_workers(), 2)

    def test_four_images_still_enter_upload_flow_with_stable_mapping(self) -> None:
        upload_items = _upload_items()
        call_order: list[int] = []

        def fake_upload(upload_item, *, task_id: str, user_id: int, generation_id: str):
            call_order.append(upload_item.image_index)
            return main.TosUploadResult(
                image_index=upload_item.image_index,
                object_key=upload_item.object_key,
                filename=upload_item.filename,
                success=True,
                elapsed_seconds=0.01,
            )

        with patch("backend.main._upload_single_tos_image", side_effect=fake_upload):
            batch = main._upload_tos_images_in_parallel(
                upload_items,
                task_id="task-1",
                user_id=123,
                generation_id="generation-1",
            )

        sorted_results = sorted(batch.results, key=lambda result: result.image_index)
        self.assertEqual(sorted(call_order), [1, 2, 3, 4])
        self.assertEqual([result.image_index for result in sorted_results], [1, 2, 3, 4])
        self.assertEqual([result.filename for result in sorted_results], [f"image_{index}.png" for index in range(1, 5)])
        self.assertTrue(all(result.success for result in batch.results))

    def test_upload_failure_preserves_existing_batch_error_result(self) -> None:
        upload_items = _upload_items()

        def fake_upload(upload_item, *, task_id: str, user_id: int, generation_id: str):
            if upload_item.image_index == 2:
                raise RuntimeError("upload failed")
            return main.TosUploadResult(
                image_index=upload_item.image_index,
                object_key=upload_item.object_key,
                filename=upload_item.filename,
                success=True,
                elapsed_seconds=0.01,
            )

        with patch("backend.main._upload_single_tos_image", side_effect=fake_upload):
            batch = main._upload_tos_images_in_parallel(
                upload_items,
                task_id="task-1",
                user_id=123,
                generation_id="generation-1",
            )

        failures = [result for result in batch.results if not result.success]
        self.assertEqual(len(batch.results), 4)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].image_index, 2)
        self.assertEqual(failures[0].object_key, "generated_images/123/generation-1/image_2.png")
        self.assertEqual(failures[0].error_type, "RuntimeError")
        self.assertEqual(failures[0].error_message, "upload failed")

    def test_tos_object_key_contract_is_unchanged(self) -> None:
        self.assertEqual(
            build_tos_object_key(123, "generation-1", 4, ".png"),
            "generated_images/123/generation-1/image_4.png",
        )


def _upload_items() -> list[main.TosUploadItem]:
    return [
        main.TosUploadItem(
            image_index=index,
            image_name=f"data{index}",
            image_bytes=f"image-{index}".encode("ascii"),
            content_type="image/png",
            object_key=f"generated_images/123/generation-1/image_{index}.png",
            filename=f"image_{index}.png",
        )
        for index in range(1, 5)
    ]


if __name__ == "__main__":
    unittest.main()
