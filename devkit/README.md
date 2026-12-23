# devkit: 개발용 시험 자료 (배포 파일에 넣지 않음)

`hand-cad-companion` 폴더와 같은 위치에 둡니다.

| 파일 | 용도 |
|---|---|
| `eval_motion.py one` / `two` | 정답을 아는 3D 손 영상(15 fps)으로 추종 정확도를 측정. 끝에 `wide`를 붙이면 16:9로 잘라 측정 |
| `data/one`, `data/two` | 한 손 209장, 양손 109장. `*_gt.json`이 정답 자세 |
| `data/gesture_run.mp4` | 모든 주요 동작이 순서대로 나오는 카메라 대용 영상. `python -m companion --video 경로` |
| `data/keypoint.csv` | 실측 손 4,787개. `python tests/check_shapes.py 경로` |
| `render_hand.py` | 정답 영상을 새로 렌더링 (bpy 필요, 장당 약 3초 이상) |
| `blender_scene.py` | 시험용 조립품을 만들고 시점과 부품 위치를 기록 |
| `blender_headless_check.py` | 창 없이 애드온을 시험 (bpy 5.2.6) |

출처: 손 모델 = npm `@webxr-input-profiles/assets` (LICENSE.md 동봉). `keypoint.csv` = github.com/kinivi/hand-gesture-recognition-mediapipe (Apache-2.0).
`gesture_run.mp4`의 뒷부분은 [HaGRID](https://github.com/hukenovs/hagrid) (Alexander Kapitanov 외)의 손 사진을 사용합니다. 사진을 자르고, 배경을 합치고, 좌우를 바꾸고, 영상으로 만들었습니다. 원본은 보증 없이 [HaGRID 라이선스](https://github.com/hukenovs/hagrid/blob/master/license/en_us.pdf)(CC BY-SA 4.0의 변형)로 제공됩니다. 이 영상도 같은 라이선스로 배포합니다.
