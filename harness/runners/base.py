"""실행기 약속."""
from abc import ABC, abstractmethod


class Runner(ABC):
    name = ""

    @abstractmethod
    def prepare(self, repo, name, branch, base):
        """세션 없이 작업 폴더만 만들고 경로를 돌려준다. 브랜치가 이미 있으면 그대로 펼친다."""

    @abstractmethod
    def start(self, path, brief, title, agent):
        """그 폴더에 세션을 띄우고 handle을 돌려준다."""

    @abstractmethod
    def status(self, handle):
        """working, finished, failed, unknown 중 하나. 확실하지 않으면 unknown이다."""

    @abstractmethod
    def stop(self, handle):
        """세션이 멈췄다고 확인되면 True."""

    @abstractmethod
    def send(self, handle, title, body_file):
        """같은 세션에 일을 더 보낸다. 앞으로 쓸 handle을 돌려준다."""

    @abstractmethod
    def find(self, path):
        """그 폴더에서 돌고 있는 세션의 handle. 없으면 None."""

    @abstractmethod
    def close_idle(self, path):
        """그 폴더의 터미널 가운데 아무것도 돌지 않는 것만 닫고, 남긴 것의 이름을 돌려준다."""

    @abstractmethod
    def remote(self, machine, repos, commands):
        """다른 기기의 터미널에서 명령을 차례로 부르고 화면에 나온 글을 돌려준다. repos는 터미널을 열 레포 후보다."""

    @abstractmethod
    def remove(self, repo, path):
        """작업 폴더를 지우고 브랜치는 남긴다. 커밋하지 않은 변경이 있으면 오류를 낸다."""
