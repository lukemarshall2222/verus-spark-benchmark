	.arch armv8-a
	.file	"good.adb"
	.text
	.align	3
	.global	good__zero_goal
	.type	good__zero_goal, %function
good__zero_goal:
.LFB2:
	.cfi_startproc
	nop
	nop
	ret
	.cfi_endproc
.LFE2:
	.size	good__zero_goal, .-good__zero_goal
	.global	good_E
	.data
	.align	1
	.type	good_E, %object
	.size	good_E, 2
good_E:
	.zero	2
	.ident	"GCC: (GNAT-FSF-builds) 16.1.0"
	.section	.note.GNU-stack,"",@progbits

	.aeabi_subsection aeabi_feature_and_bits, optional, ULEB128
	.aeabi_attribute Tag_Feature_BTI, 0
	.aeabi_attribute Tag_Feature_PAC, 0
	.aeabi_attribute Tag_Feature_GCS, 0
