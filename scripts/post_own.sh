#!/bin/bash
# 직접 쓴 글(작업표 JSON)을 Write 워크플로로 올린다. 접속 안 되는 러너면 최대 5번 다시 띄운다.
# 사용: scripts/post_own.sh 글.json   (미리보기: PYTHONPATH=scripts python3 scripts/tistory_own.py preview 글.json 출력폴더)
set -u
R=dragon-cyber11/scripts; D=$(mktemp -d)
last() { gh api "repos/$R/actions/workflows/write.yml/runs?per_page=1" --jq '.workflow_runs[0].id // 0'; }
for t in 1 2 3 4 5; do
  old=$(last)
  python3 -c "import json,sys;json.dump({'ref':'main','inputs':{'post':open(sys.argv[1],encoding='utf-8').read()}},open(sys.argv[2],'w'),ensure_ascii=False)" "$1" "$D/body.json"
  gh api -X POST "repos/$R/actions/workflows/write.yml/dispatches" --input "$D/body.json" || exit 1
  id=$old; while [ "$id" = "$old" ]; do sleep 3; id=$(last); done
  while [ "$(gh api "repos/$R/actions/runs/$id" --jq .status)" != completed ]; do sleep 6; done
  j=$(gh api "repos/$R/actions/runs/$id/jobs" --jq '.jobs[0].id')
  gh api "repos/$R/actions/jobs/$j/logs" | sed 's/^[0-9T:.-]*Z //' | grep -v '36;1m' > "$D/run.log"
  c=$(gh api "repos/$R/actions/runs/$id" --jq .conclusion)
  echo "run $id try $t $c"
  grep -E "완료|실패|글자|카테고리|추가 누른|이름 넣은|태그|로그인|Error|멈춤|관리 화면|접속이 안|사진|한도|이미" "$D/run.log" | cut -c1-900
  [ "$c" = success ] && exit 0
  grep -qE "접속이 안 됨|SiteUnreachable" "$D/run.log" && continue
  sed -n '/글 준비 완료/,/##\[error\]/p' "$D/run.log" | cut -c1-200 | head -150      # 원인을 바로 보게
  exit 1
done
exit 1
