"""单个 Windows Shell 回收操作。无法回收时由预操作回调中止。"""
from pathlib import Path


def move_to_bin(path: Path, still_valid):
    import pythoncom
    from win32com.shell import shell, shellcon
    from win32com.server.exception import COMException
    from win32com.server.policy import DesignatedWrapPolicy

    class Receipt(DesignatedWrapPolicy):
        def __init__(self):
            self._wrap_(self)

        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = ["PreDeleteItem", "PostDeleteItem", "StartOperations", "FinishOperations",
                            "UpdateProgress", "PauseTimer", "ResumeTimer", "ResetTimer",
                            "PreRenameItem", "PostRenameItem", "PreMoveItem", "PostMoveItem",
                            "PreCopyItem", "PostCopyItem", "PreNewItem", "PostNewItem"]
        recycled = False

        def PreDeleteItem(self, flags, item):
            if (not flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE or not still_valid()
                    or Path(item.GetDisplayName(shellcon.SIGDN_FILESYSPATH)) != path):
                raise COMException(scode=-2147467260)  # E_ABORT

        def PostDeleteItem(self, flags, item, hr, recycled):
            self.recycled = bool(0 <= hr < 0x80000000 and recycled and flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE)

        def StartOperations(self, *args):
            pass

        FinishOperations = UpdateProgress = PauseTimer = ResumeTimer = ResetTimer = StartOperations
        PreRenameItem = PostRenameItem = PreMoveItem = PostMoveItem = StartOperations
        PreCopyItem = PostCopyItem = PreNewItem = PostNewItem = StartOperations

    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        op = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None, pythoncom.CLSCTX_INPROC_SERVER,
                                        shell.IID_IFileOperation)
        # FOFX_RECYCLEONDELETE + FOFX_ADDUNDORECORD。禁止系统将不可回收项改为永久删除。
        op.SetOperationFlags(0x00080000 | 0x20000000 | shellcon.FOFX_EARLYFAILURE |
                             shellcon.FOF_NO_CONNECTED_ELEMENTS | shellcon.FOF_WANTNUKEWARNING |
                             shellcon.FOF_SILENT | shellcon.FOF_NOERRORUI | shellcon.FOF_NOCONFIRMATION)
        item = shell.SHCreateItemFromParsingName(str(path), None, shell.IID_IShellItem)
        receipt = Receipt()
        op.DeleteItem(item, pythoncom.WrapObject(receipt, shell.IID_IFileOperationProgressSink))
        if not still_valid():
            return False
        op.PerformOperations()
        return receipt.recycled and not op.GetAnyOperationsAborted() and not path.exists()
    finally:
        pythoncom.CoUninitialize()
