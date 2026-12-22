	.arch armv8-a
	.file	"probe.adb"
	.text
	.section	.rodata
	.align	3
.LC2:
	.ascii	"probe.adb"
	.zero	1
	.text
	.align	3
	.type	probe__good___wrapped_statements.0, %function
probe__good___wrapped_statements.0:
.LFB3:
	.cfi_startproc
	stp	x29, x30, [sp, -32]!
	.cfi_def_cfa_offset 32
	.cfi_offset 29, -32
	.cfi_offset 30, -24
	mov	x29, sp
	mov	x0, x18
	str	x18, [sp, 24]
	ldr	w2, [x0]
	mov	w1, 2147483647
	cmp	w2, w1
	bne	.L2
	mov	w1, 6
	adrp	x0, .LC2
	add	x0, x0, :lo12:.LC2
	bl	__gnat_rcheck_CE_Overflow_Check
.L2:
	ldr	w1, [x0]
	add	w1, w1, 1
	str	w1, [x0]
	nop
	ldp	x29, x30, [sp], 32
	.cfi_restore 30
	.cfi_restore 29
	.cfi_def_cfa_offset 0
	ret
	.cfi_endproc
.LFE3:
	.size	probe__good___wrapped_statements.0, .-probe__good___wrapped_statements.0
	.section	.rodata
	.align	3
.LC3:
	.ascii	"failed precondition from probe.ads:10"
	.align	3
.LC4:
	.ascii	"probe.ads"
	.zero	1
	.align	3
.LC5:
	.ascii	"failed postcondition from probe.ads:11"
	.text
	.align	3
	.global	probe__good
	.type	probe__good, %function
probe__good:
.LFB2:
	.cfi_startproc
	stp	x29, x30, [sp, -80]!
	.cfi_def_cfa_offset 80
	.cfi_offset 29, -80
	.cfi_offset 30, -72
	mov	x29, sp
	stp	x19, x20, [sp, 16]
	str	x21, [sp, 32]
	.cfi_offset 19, -64
	.cfi_offset 20, -56
	.cfi_offset 21, -48
	str	w0, [sp, 60]
	add	x0, sp, 80
	str	x0, [sp, 72]
	ldr	w0, [sp, 60]
	str	w0, [sp, 64]
	ldr	w1, [sp, 64]
	mov	w0, 2147483647
	cmp	w1, w0
	bne	.L5
	adrp	x0, .LC3
	add	x2, x0, :lo12:.LC3
	adrp	x0, .LC0
	add	x3, x0, :lo12:.LC0
	mov	x0, x2
	mov	x1, x3
	bl	system__assertions__raise_assert_failure
.L5:
	ldr	w19, [sp, 64]
	add	x0, sp, 64
	mov	x18, x0
	bl	probe__good___wrapped_statements.0
	mov	w0, 2147483647
	cmp	w19, w0
	bne	.L6
	mov	w1, 11
	adrp	x0, .LC4
	add	x0, x0, :lo12:.LC4
	bl	__gnat_rcheck_CE_Overflow_Check
.L6:
	add	w1, w19, 1
	ldr	w0, [sp, 64]
	cmp	w1, w0
	beq	.L10
	adrp	x0, .LC5
	add	x20, x0, :lo12:.LC5
	adrp	x0, .LC1
	add	x21, x0, :lo12:.LC1
	mov	x0, x20
	mov	x1, x21
	bl	system__assertions__raise_assert_failure
.L10:
	nop
	ldr	w0, [sp, 64]
	ldp	x19, x20, [sp, 16]
	ldr	x21, [sp, 32]
	ldp	x29, x30, [sp], 80
	.cfi_restore 30
	.cfi_restore 29
	.cfi_restore 21
	.cfi_restore 19
	.cfi_restore 20
	.cfi_def_cfa_offset 0
	ret
	.cfi_endproc
.LFE2:
	.size	probe__good, .-probe__good
	.section	.rodata
	.align	3
.LC0:
	.word	1
	.word	37
	.align	3
.LC1:
	.word	1
	.word	38
	.text
	.align	3
	.type	probe__bad___wrapped_statements.1, %function
probe__bad___wrapped_statements.1:
.LFB5:
	.cfi_startproc
	stp	x29, x30, [sp, -32]!
	.cfi_def_cfa_offset 32
	.cfi_offset 29, -32
	.cfi_offset 30, -24
	mov	x29, sp
	mov	x0, x18
	str	x18, [sp, 24]
	ldr	w2, [x0]
	mov	w1, 2147483647
	cmp	w2, w1
	bne	.L12
	mov	w1, 11
	adrp	x0, .LC2
	add	x0, x0, :lo12:.LC2
	bl	__gnat_rcheck_CE_Overflow_Check
.L12:
	ldr	w1, [x0]
	add	w1, w1, 1
	str	w1, [x0]
	nop
	ldp	x29, x30, [sp], 32
	.cfi_restore 30
	.cfi_restore 29
	.cfi_def_cfa_offset 0
	ret
	.cfi_endproc
.LFE5:
	.size	probe__bad___wrapped_statements.1, .-probe__bad___wrapped_statements.1
	.section	.rodata
	.align	3
.LC6:
	.ascii	"failed postcondition from probe.ads:16"
	.text
	.align	3
	.global	probe__bad
	.type	probe__bad, %function
probe__bad:
.LFB4:
	.cfi_startproc
	stp	x29, x30, [sp, -80]!
	.cfi_def_cfa_offset 80
	.cfi_offset 29, -80
	.cfi_offset 30, -72
	mov	x29, sp
	stp	x19, x20, [sp, 16]
	str	x21, [sp, 32]
	.cfi_offset 19, -64
	.cfi_offset 20, -56
	.cfi_offset 21, -48
	str	w0, [sp, 60]
	add	x0, sp, 80
	str	x0, [sp, 72]
	ldr	w0, [sp, 60]
	str	w0, [sp, 64]
	ldr	w19, [sp, 64]
	add	x0, sp, 64
	mov	x18, x0
	bl	probe__bad___wrapped_statements.1
	mov	w0, 2147483646
	cmp	w19, w0
	blt	.L15
	mov	w1, 16
	adrp	x0, .LC4
	add	x0, x0, :lo12:.LC4
	bl	__gnat_rcheck_CE_Overflow_Check
.L15:
	add	w1, w19, 2
	ldr	w0, [sp, 64]
	cmp	w1, w0
	beq	.L19
	adrp	x0, .LC6
	add	x20, x0, :lo12:.LC6
	adrp	x0, .LC1
	add	x21, x0, :lo12:.LC1
	mov	x0, x20
	mov	x1, x21
	bl	system__assertions__raise_assert_failure
.L19:
	nop
	ldr	w0, [sp, 64]
	ldp	x19, x20, [sp, 16]
	ldr	x21, [sp, 32]
	ldp	x29, x30, [sp], 80
	.cfi_restore 30
	.cfi_restore 29
	.cfi_restore 21
	.cfi_restore 19
	.cfi_restore 20
	.cfi_def_cfa_offset 0
	ret
	.cfi_endproc
.LFE4:
	.size	probe__bad, .-probe__bad
	.align	3
	.global	probe__touch_state
	.type	probe__touch_state, %function
probe__touch_state:
.LFB6:
	.cfi_startproc
	sub	sp, sp, #16
	.cfi_def_cfa_offset 16
	str	w0, [sp, 12]
	adrp	x0, probe__state
	add	x0, x0, :lo12:probe__state
	ldr	w1, [sp, 12]
	str	w1, [x0]
	nop
	add	sp, sp, 16
	.cfi_def_cfa_offset 0
	ret
	.cfi_endproc
.LFE6:
	.size	probe__touch_state, .-probe__touch_state
	.align	3
	.global	probe___elabb
	.type	probe___elabb, %function
probe___elabb:
.LFB0:
	.cfi_startproc
	stp	x29, x30, [sp, -16]!
	.cfi_def_cfa_offset 16
	.cfi_offset 29, -16
	.cfi_offset 30, -8
	mov	x29, sp
	adrp	x0, probe__seed
	add	x0, x0, :lo12:probe__seed
	ldr	w0, [x0]
	cmp	w0, 0
	blt	.L23
	adrp	x0, probe__seed
	add	x0, x0, :lo12:probe__seed
	ldr	w0, [x0]
	cmp	w0, 10
	ble	.L24
.L23:
	mov	w1, 2
	adrp	x0, .LC2
	add	x0, x0, :lo12:.LC2
	bl	__gnat_rcheck_CE_Range_Check
.L24:
	adrp	x0, probe__seed
	add	x0, x0, :lo12:probe__seed
	ldr	w1, [x0]
	adrp	x0, probe__body_value
	add	x0, x0, :lo12:probe__body_value
	str	w1, [x0]
	adrp	x0, probe__seed
	add	x0, x0, :lo12:probe__seed
	ldr	w0, [x0]
	cmp	w0, 0
	blt	.L25
	adrp	x0, probe__seed
	add	x0, x0, :lo12:probe__seed
	ldr	w0, [x0]
	cmp	w0, 10
	ble	.L26
.L25:
	mov	w1, 19
	adrp	x0, .LC2
	add	x0, x0, :lo12:.LC2
	bl	__gnat_rcheck_CE_Range_Check
.L26:
	adrp	x0, probe__seed
	add	x0, x0, :lo12:probe__seed
	ldr	w1, [x0]
	adrp	x0, probe__body_value
	add	x0, x0, :lo12:probe__body_value
	str	w1, [x0]
	nop
	ldp	x29, x30, [sp], 16
	.cfi_restore 30
	.cfi_restore 29
	.cfi_def_cfa_offset 0
	ret
	.cfi_endproc
.LFE0:
	.size	probe___elabb, .-probe___elabb
	.global	probe_E
	.data
	.align	1
	.type	probe_E, %object
	.size	probe_E, 2
probe_E:
	.zero	2
	.global	probe__state
	.align	2
	.type	probe__state, %object
	.size	probe__state, 4
probe__state:
	.zero	4
	.global	probe__seed
	.align	2
	.type	probe__seed, %object
	.size	probe__seed, 4
probe__seed:
	.word	1
	.global	probe__spec_value
	.align	2
	.type	probe__spec_value, %object
	.size	probe__spec_value, 4
probe__spec_value:
	.word	1
	.local	probe__body_value
	.comm	probe__body_value,4,4
	.ident	"GCC: (GNAT-FSF-builds) 16.1.0"
	.section	.note.GNU-stack,"",@progbits

	.aeabi_subsection aeabi_feature_and_bits, optional, ULEB128
	.aeabi_attribute Tag_Feature_BTI, 0
	.aeabi_attribute Tag_Feature_PAC, 0
	.aeabi_attribute Tag_Feature_GCS, 0
