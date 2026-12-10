@Library('sandcorp') _

// production 배포. 이 잡은 production 브랜치 push 로만 돈다.
// 이미지 확인·ROLLBACK_SHA·커밋 상태 sandcorp/deploy 는 공용 라이브러리 sandcorpDeploy 가 맡고,
// 올리는 순서는 deploy/deploy.sh 에 있다. Jenkins 설정에서 받는 값:
//   DEPLOY_AGENT   배포를 도는 에이전트 라벨
//   AX_DEPLOY_DIR  환경 파일(.env)이 있는 폴더(compose 프로젝트 폴더). 전역 DEPLOY_DIR 은 다른 서비스 것이라 읽지 않는다.
// 라이브러리의 deployDir 인자는 쓰지 않는다 — 그 폴더에 저장소를 checkout 한다.

// 비면 라이브러리 기본 에이전트로 가므로 여기서 멈춘다.
if (!env.DEPLOY_AGENT?.trim()) {
  error('Jenkins 설정에 DEPLOY_AGENT 가 없다')
}

if (!env.AX_DEPLOY_DIR?.trim()) {
  error('AX_DEPLOY_DIR 없음')
}

sandcorpDeploy(
  name: 'AX',
  deployFrom: 'production',
  deployNode: env.DEPLOY_AGENT,
  images: [[repo: 'ghcr.io/sandcorporation/sandcorp-ax', envVar: 'APP_IMAGE']],
  imageWaitHint: 'https://github.com/sandcorporation/sandcorp-ax/actions/workflows/release.yml',
  // 라이브러리 필수 인자. compose 는 저장소의 docker-compose.prod.yml + AX_DEPLOY_DIR/.env 다(deploy/deploy.sh).
  composeProject: 'sandcorp-ax',
  deployScript: 'deploy/deploy.sh',
  autoRollback: false,
  timeoutMinutes: 10,
)
