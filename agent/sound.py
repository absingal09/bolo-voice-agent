"""The PC's master volume, set directly so that mute and unmute never act as a toggle."""
import ctypes
from ctypes import wintypes

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT

STEP = 0.1  # one "volume up" is 10%


class _Volume(comtypes.IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [  # the order is fixed by Windows; the ones we don't use only hold their place
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p)),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p)),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], ctypes.POINTER(ctypes.c_uint))),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], ctypes.c_float), (["in"], ctypes.c_void_p)),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], ctypes.c_float), (["in"], ctypes.c_void_p)),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], ctypes.POINTER(ctypes.c_float))),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], ctypes.POINTER(ctypes.c_float))),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], ctypes.c_uint), (["in"], ctypes.c_float), (["in"], ctypes.c_void_p)),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], ctypes.c_uint), (["in"], ctypes.c_float), (["in"], ctypes.c_void_p)),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], ctypes.c_uint), (["out"], ctypes.POINTER(ctypes.c_float))),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], ctypes.c_uint), (["out"], ctypes.POINTER(ctypes.c_float))),
        COMMETHOD([], HRESULT, "SetMute", (["in"], wintypes.BOOL), (["in"], ctypes.c_void_p)),
        COMMETHOD([], HRESULT, "GetMute", (["out"], ctypes.POINTER(wintypes.BOOL)))]


class _Device(comtypes.IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [COMMETHOD([], HRESULT, "Activate", (["in"], ctypes.POINTER(GUID)), (["in"], wintypes.DWORD),
                           (["in"], ctypes.c_void_p), (["out"], ctypes.POINTER(ctypes.POINTER(_Volume))))]


class _Devices(comtypes.IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], wintypes.DWORD), (["in"], wintypes.DWORD), (["in"], ctypes.c_void_p)),
                 COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], wintypes.DWORD), (["in"], wintypes.DWORD),
                           (["out"], ctypes.POINTER(ctypes.POINTER(_Device))))]


def _master():
    """Looked up every time, because the user may switch between speakers and headphones."""
    devices = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=_Devices)
    return devices.GetDefaultAudioEndpoint(0, 1).Activate(ctypes.byref(_Volume._iid_), 23, None)


def get():
    """(level from 0 to 1, muted)"""
    master = _master()
    return master.GetMasterVolumeLevelScalar(), bool(master.GetMute())


def put(level, muted):
    master = _master()
    master.SetMasterVolumeLevelScalar(min(1.0, max(0.0, level)), None)
    master.SetMute(muted, None)


def after(change, level, muted):
    """What the volume should become. Turning it up also unmutes, as the keyboard key does."""
    return {"up": (min(1.0, level + STEP), False), "down": (max(0.0, level - STEP), muted),
            "mute": (level, True), "unmute": (level, False)}[change]
