"""Progress bars that measure something: every long step reports how many items it has finished out of how many."""
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeRemainingColumn


def make_progress(console=None) -> Progress:
    return Progress(SpinnerColumn(spinner_name="line"), TextColumn("[progress.description]{task.description}"),
                    BarColumn(), TaskProgressColumn(), TimeRemainingColumn(), console=console)


def updater(progress: Progress, task, prefix: str = ""):
    """Callback(msg, done=None, total=None) that moves a task's bar; leave done/total out to only change the text."""
    def cb(msg: str, done: int | None = None, total: int | None = None) -> None:
        kw = {"description": f"{prefix}{msg}"}
        if total is not None:
            kw["total"] = total
        if done is not None:
            kw["completed"] = done
        progress.update(task, **kw)
    return cb
